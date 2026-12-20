"""Screenshots of the sections of the Settings page.

Run ``python -m tests.settings_screenshots <folder>`` from the repository
root, with the ``browser`` dependency group that ``docs/Web-App.md`` names.
The script serves the app as the browser tests do: on a settings directory in
a temporary folder, over a store that holds the rows of
:func:`~tests.test_settings_env.hand_written`, each ``--row`` and the keys of
:data:`~tests.test_settings_env.TEST_KEYS`. It writes one PNG for each
section and each width to ``<folder>``, as ``<section>-<width>.png``, and
prints the path of each one.

- ``--section <id>`` gives a section of
  :data:`~webapp.settings_page.SECTIONS`, such as ``limits``. With no
  ``--section``, the script writes each section.
- ``--width <px>`` gives a width of the window. The defaults are 1280 and 390.
- ``--row <VAR>=<value>`` adds a settings row to the store, such as
  ``--row KATRA_MODEL_BASE_VENDOR=openai``.
- ``--open`` opens each closed panel of the page before the screenshots.

Each option except ``--open`` takes more than one value when you give it
again.
"""

from __future__ import annotations

import argparse
import tempfile
from collections.abc import Sequence
from pathlib import Path

from tests.test_browser import opened, serve
from tests.test_settings_env import hand_written, settings_app
from webapp.settings_page import SECTIONS, Section

#: The default widths of the window: a desktop and a phone.
WIDTHS = (1280, 390)

#: The height of the window. A screenshot of a section holds the whole
#: section, whatever the height.
HEIGHT = 900


def shoot(
    browser,
    url: str,
    folder: Path,
    sections: Sequence[Section],
    widths: Sequence[int],
    *,
    open_panels: bool,
) -> list[Path]:
    """Write a PNG of each of ``sections`` at each of ``widths`` to
    ``folder``, as ``<section>-<width>.png``, and give the paths in that
    order. ``url`` is the address of the Settings page. With
    ``open_panels``, each closed panel of the page opens first. A script
    error of the page raises :class:`RuntimeError`, because a screenshot of
    a broken page shows a state that no person sees."""
    page, errors = opened(browser, url)
    page.wait_for_selector("#settings-sections [data-key]")
    if open_panels:
        for details in page.locator("#settings-sections details").all():
            details.evaluate("element => { element.open = true; }")
    paths = []
    for width in widths:
        page.set_viewport_size({"width": width, "height": HEIGHT})
        for section in sections:
            path = folder / f"{section}-{width}.png"
            page.locator(f"#{section}").screenshot(path=str(path))
            paths.append(path)
    page.close()
    if errors:
        raise RuntimeError(f"the Settings page raised script errors: {errors}")
    return paths


def _row(text: str) -> tuple[str, str]:
    """The variable and the value of a ``--row`` option."""
    var, sep, value = text.partition("=")
    if not sep:
        raise argparse.ArgumentTypeError(f"{text!r} is not <VAR>=<value>")
    return var, value


def main(argv: Sequence[str] | None = None) -> int:
    """Serve the app, write the screenshots and print the path of each."""
    parser = argparse.ArgumentParser(
        prog="python -m tests.settings_screenshots",
        description="Write screenshots of the sections of the Settings page.",
    )
    parser.add_argument("folder", type=Path)
    parser.add_argument("--section", action="append", choices=list(SECTIONS))
    parser.add_argument("--width", action="append", type=int)
    parser.add_argument("--row", action="append", type=_row, default=[])
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args(argv)
    args.folder.mkdir(parents=True, exist_ok=True)

    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory() as directory, sync_playwright() as playwright:
        app, _ = settings_app(Path(directory), hand_written(**dict(args.row)))
        browser = playwright.chromium.launch()
        for url in serve(app):
            paths = shoot(
                browser,
                url + "/settings",
                args.folder,
                args.section or tuple(SECTIONS),
                args.width or WIDTHS,
                open_panels=args.open,
            )
        browser.close()
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
