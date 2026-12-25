"""Draw an ``export`` image of each development case for the reading eval set.

Each image is the drawing of the case's blessed model as the report draws a
model: ``webapp/static/model_diagram.js`` in headless Chromium, with the
report's style, element colours and crossings, and the legend under it. So
the image states what the answer states, in the drawing that the review page
shows. ``model_diagram.js`` draws a model and reads no Mermaid text, so the
image carries the facts of the Mermaid text that
:func:`~katra.mermaid.model_mermaid` writes for the case, in the report's
drawing.

Each case gets ``readings/<case ID>-export/`` with ``image.png`` and an
``entry.json`` that names the case and the digest of the model that the
image shows. Any other case loses its export folder; no other entry changes.

**Only the cases a diagnosis may read.** A holdout case gets no image, as it
gets no diagram in ``evals/build_diagrams.py``: the image is its reference
model in another form, and a score of a reading reads its losses
(:func:`~evals.harness.reference.development_cases`).

**The bytes repeat on one machine.** The page loads no font, no network and
no clock, and Chromium writes the same PNG for the same pixels. Another
machine can draw a text with other system fonts, so its bytes can differ.

It needs the ``browser`` group and Chromium (``uv sync --group browser`` and
``uv run playwright install chromium``). Run ``python
evals/build_reading_exports.py``. It is offline.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from evals.harness.entry_refusal import ENTRY_ERRORS, refuse_entry
from evals.harness.paths import CORPUS_DIR, EVALS_ROOT
from evals.harness.reading_set import (
    ANSWER_FILE,
    ENTRY_FILE,
    IMAGE_STEM,
    READINGS,
    ReadingEntry,
)
from evals.harness.reference import (
    GoldenCase,
    development_cases,
    load_corpus,
    read_digest,
)
from katra.analysis import crossings_by_flow
from katra.element_hues import element_hues
from katra.graph_api import RecordGraph
from katra.system_model import ELEMENT_TYPE_NOUNS
from webapp.page import WORKSPACE_STYLE, client_scripts

#: The suffix of the folder of each case's export.
EXPORT = "-export"
#: The viewport of the page: wide enough for the widest case's drawing.
VIEWPORT = {"width": 2400, "height": 1600}

#: The report page's first style block, with the workspace style where the
#: page puts it.
_REPORT = (EVALS_ROOT.parent / "webapp/report_view.html").read_text(encoding="utf-8")
_STYLE = _REPORT[
    _REPORT.index(">", _REPORT.index("<style")) + 1 : _REPORT.index("</style>")
].replace("<!--workspace_style-->", WORKSPACE_STYLE)
#: The page: the report's style and palette, a figure, the DOM helpers and
#: the drawing module.
_PAGE = (
    f"<!doctype html><style>{_STYLE}"
    " body { margin: 0; } #d { display: inline-block; padding: 16px; margin: 0;"
    " background: var(--surface); } #d > svg { max-width: none; }"
    '</style><div class="viz-root"><figure class="model-diagram" id="d"></figure></div>'
    f"<script>{client_scripts('dom.js', 'model_diagram.js')}</script>"
)

#: Draws the model into the figure, with its legend under it, as the report
#: does. Every name reaches the page as an argument, never as markup.
_DRAW = """([model, hues, crossings, nouns]) => {
  const figure = document.getElementById('d');
  const drawing = modelDiagram.draw(model, {
    typeNouns: nouns, crossings, flowLabels: {}, assumed: new Set(),
    paint: (node, id) => {
      if (Object.hasOwn(hues, id)) node.style.setProperty('--h', String(hues[id]));
      return node;
    },
    ariaLabel: () => 'Diagram of the system model',
  });
  drawing.style.width = `${drawing.viewBox.baseVal.width}px`;
  const caption = document.createElement('figcaption');
  caption.append(modelDiagram.legend(nouns));
  figure.replaceChildren(drawing, caption);
}"""


def _arguments(case: GoldenCase) -> list[object]:
    model = case.model
    return [
        model.model_dump(mode="json"),
        dict(element_hues(RecordGraph(model, None, prepared=model))),
        [
            {"flow_id": flow_id, "decided": crossing.decided}
            for flow_id, crossing in crossings_by_flow(model).items()
        ],
        dict(ELEMENT_TYPE_NOUNS),
    ]


def render(browser, case: GoldenCase) -> bytes:
    """The PNG of the export image of ``case``."""
    page = browser.new_page(
        viewport=VIEWPORT, device_scale_factor=1, color_scheme="light"
    )
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.set_content(_PAGE)
        page.evaluate(_DRAW, _arguments(case))
        png = page.locator("#d").screenshot(animations="disabled")
    finally:
        page.close()
    if errors:
        raise RuntimeError(f"{case.id}: the drawing failed: {'; '.join(errors)}")
    return png


def _stale(folder: Path, cases: set[str]) -> bool:
    """Whether ``folder`` is the export folder of a case outside ``cases``,
    the development cases. Any other entry, such as an owner's export,
    stays."""
    try:
        entry = ReadingEntry.model_validate_json(
            (folder / ENTRY_FILE).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return False
    return (
        entry.kind == "export"
        and entry.case is not None
        and folder.name == f"{entry.case}{EXPORT}"
        and entry.case not in cases
    )


def main() -> int:
    """Write the export folder of each development case, and remove the
    export folder of any other case."""
    from playwright.sync_api import sync_playwright

    try:
        cases = development_cases(load_corpus(CORPUS_DIR))
    except ENTRY_ERRORS as exc:
        return refuse_entry(exc)
    READINGS.mkdir(exist_ok=True)
    development = {case.id for case in cases}
    for folder in READINGS.glob(f"*{EXPORT}"):
        if _stale(folder, development):
            shutil.rmtree(folder)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            for case in cases:
                folder = READINGS / f"{case.id}{EXPORT}"
                folder.mkdir(exist_ok=True)
                entry = ReadingEntry(
                    kind="export",
                    case=case.id,
                    drawn_sha256=read_digest(CORPUS_DIR / case.id / ANSWER_FILE),
                )
                (folder / ENTRY_FILE).write_text(
                    json.dumps(entry.model_dump(), indent=2) + "\n", encoding="utf-8"
                )
                (folder / f"{IMAGE_STEM}.png").write_bytes(render(browser, case))
        finally:
            browser.close()
    print(f"wrote {len(cases)} export images to {READINGS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
