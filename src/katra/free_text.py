"""The rule for text that a model writes and a person reads.

A lane writes titles, descriptions, justifications and mitigations. A critic
writes reasons and, where its package holds no question line, the free-text
subject of a question. An extraction writes
element names, descriptions and notes. A source can instruct the model, so
each of these texts is untrusted, and the pages show it to the submitter, to an
administrator and to an integrator.

The rule has two parts, and :func:`free_text_fault` is the one reader of both:

* **A character allow list.** Each character is a letter, a mark, a digit, a
  punctuation mark, a symbol or the space separator, by Unicode general
  category. So the rule refuses each control and formatting character: a line
  break, a bidi override or isolate, a zero-width character, and a private-use
  or unassigned code point. It also refuses each character that a report
  shows as its code point (:func:`~katra.visible_text.shown_as_code_point`):
  a variation selector, a Hangul filler and an emoji among them.
* **No address.** The text holds no scheme URL, no ``www.`` name and no e-mail
  address. A bare domain passes, because honest text names libraries such as
  ``socket.io``. The search reads the text's NFKC form, so a fullwidth ``＠``
  or ``：／／`` counts as the ASCII one.

Over the archived reports, no honest question, title, mitigation or reason
holds an address; #2506 gives the counts. A text the rule refuses goes to the
bounded re-ask of its node: the critic's ``recritic``, the lane's schema
re-ask, and the extraction's repair.

A verbatim quote is not model-written text. It must match its source, and a
source can hold an address, so each caller names the fields that quote.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterator
from typing import Literal

from katra.emoji import EMOJI
from katra.visible_text import shown_as_code_point

#: The major Unicode general categories of a character the rule admits: a
#: letter, a mark, a digit, a punctuation mark and a symbol. The one other
#: category it admits is :data:`SPACE_CATEGORY`.
MajorCategory = Literal["L", "M", "N", "P", "S"]
ALLOWED_MAJOR_CATEGORIES: frozenset[MajorCategory] = frozenset(
    {"L", "M", "N", "P", "S"}
)
#: The space separator, which holds the space and the no-break spaces.
SPACE_CATEGORY = "Zs"

#: A scheme URL, a ``www.`` name or an e-mail address. A scheme followed
#: only by closing punctuation and then a space or the end of the text names
#: no address, so "callback URLs can start with http://" passes; any other
#: character after the ``://`` starts an address. Each branch starts where its
#: run starts, so one search stays linear in the text.
ADDRESS_PATTERN = re.compile(
    r"(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*://(?![.,;:!?)\]'\"]*(?:\s|$))"
    r"|(?<![\w.-])www\."
    r"|(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
    re.IGNORECASE,
)


def free_text_fault(text: str) -> str | None:
    """Why the rule refuses ``text``, or ``None`` where it admits it.

    **The one reader of the rule.** The reason names the character by its
    code point or the kind of address, and never repeats the text, so a
    re-ask or a mark that carries the reason does not carry the refused
    words. An emoji can be a symbol, a punctuation mark or a letter by its
    category, so its reason says that the service treats it as an emoji.
    """
    for char in text:
        category = unicodedata.category(char)
        allowed = category[0] in ALLOWED_MAJOR_CATEGORIES or category == SPACE_CATEGORY
        if char in EMOJI:
            return (
                f"holds the character U+{ord(char):04X}, which the service"
                " treats as an emoji; write it in words, or use a plain sign"
                " such as \u2192 (U+2192)"
            )
        if not allowed or shown_as_code_point(char):
            return (
                f"holds the character U+{ord(char):04X} (category {category});"
                " write letters, digits, punctuation, symbols and spaces only,"
                " with no emoji, on one line"
            )
    if ADDRESS_PATTERN.search(unicodedata.normalize("NFKC", text)):
        return (
            "holds a web address or an e-mail address; name the thing it"
            " points to in words, with no address"
        )
    return None


def free_text_faults(
    data: object, *, verbatim: Collection[str] = (), at: str = ""
) -> Iterator[tuple[str, str]]:
    """Each string in the JSON value ``data`` that the rule refuses: its
    place, as dotted keys and list indexes, and the reason.

    A key in ``verbatim`` holds quoted words, and the walk skips its value.
    """
    match data:
        case str():
            reason = free_text_fault(data)
            if reason is not None:
                yield at, reason
        case dict():
            for key, value in data.items():
                if key not in verbatim:
                    place = f"{at}.{key}" if at else str(key)
                    yield from free_text_faults(value, verbatim=verbatim, at=place)
        case list():
            for index, value in enumerate(data):
                place = f"{at}.{index}" if at else str(index)
                yield from free_text_faults(value, verbatim=verbatim, at=place)
