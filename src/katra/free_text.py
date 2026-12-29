"""The rule for text that a model writes and a person reads.

A lane writes titles, descriptions, justifications and mitigations. A critic
writes reasons and, where its package holds no question line, the free-text
subject of a question. An extraction writes element names, descriptions and
notes. A source can instruct the model, so each of these texts is untrusted,
and the pages show it to the submitter, to an administrator and to an
integrator.

The rule has two parts, and :func:`free_text_fault` is the one reader of both:

* **A character allow list.** Each character is a letter, a mark, a digit, a
  punctuation mark, a symbol or the space separator, by Unicode general
  category, and no character that a report shows as its code point. The
  character policy holds this part
  (:func:`~katra.characters.free_text_character_fault`).
* **No address.** The text holds no scheme URL, no ``www.`` name and no e-mail
  address. A bare domain passes, because honest text names libraries such as
  ``socket.io``. The search reads the text's NFKC form, so a fullwidth ``＠``
  or ``：／／`` counts as the ASCII one.

Over the archived reports, no honest question, title, mitigation or reason
holds an address; #2506 gives the counts. A text the rule refuses goes to the
bounded re-ask of its node: the critic's ``recritic``, the lane's schema
re-ask, and the extraction's repair.

A verbatim quote is not model-written text. It must match its source, and a
source can hold an address, so each caller names the fields that the rule does
not read.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Iterator

from katra.characters import free_text_character_fault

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
    words. The character part comes first.
    """
    if (reason := free_text_character_fault(text)) is not None:
        return reason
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

    The walk skips the value of each key in ``verbatim``, such as a quote.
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
