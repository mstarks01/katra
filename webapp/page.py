"""One page, served safely: what authorises it, and what escapes into it.

The three apps — the first-run app, the review app and the sitting app — each
serve HTML built from a template string. The review app and the sitting app
bind loopback and serve one operator. The first-run app binds the address of
its network settings and serves the person of each logged-in account. All
three put the reader's own text into that HTML, and the first-run app also puts
a submitter's untrusted prose there. Getting a value into a page safely is
therefore one problem with one answer, and this module is that answer.

A page declares what it does, and the policy follows. :class:`Grants` names the
four things a local page may be authorised to do, and :meth:`Grants.policy`
turns that declaration into the header. Every field defaults to ``False``, so a
page that says nothing is granted nothing, and falls through to
``default-src 'none'`` (OWASP A02, deny by default). The three closed directives
are spelled on every policy rather than left to fall back, because none of them
falls back to ``default-src``. Without them a policy can read as total and still
leave a page framable.

Where a value lands decides its escape, and there are exactly two places.
:func:`escape` is for markup, where the value sits in element text or an
attribute. :func:`script_json` is for a ``<script>`` block, which decodes no
HTML entities, so ``html.escape`` would deliver ``&quot;`` where a quote was. It
also closes every ``<`` as ``\u003c``, because a value that spells
``</script>`` ends the block, and everything after it parses as HTML. That last
one is the stored-input XSS this module exists to make unspellable (OWASP A05,
LLM05). The first-run app's report payload carries a submitter's own
description, and it takes the same escape as any other value in a script block,
through the same function.

The nonce is stamped before the fields are filled, and never after. A field's
value is content, and content that happens to spell the placeholder must come
back as those characters rather than become a live nonce.

:func:`is_same_origin` and ``frame-ancestors 'none'`` sit here together on
purpose. They are one control in two halves, and neither replaces the other. A
page framed by somebody else sends requests the header check passes, because
they really do come from this app's own page, and only the directive stops the
frame. Splitting them across modules is how one of them gets edited alone.
"""

from __future__ import annotations

import asyncio
import html
import json
import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import parse_qsl

import anyio.to_thread
from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ValidationError
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from katra.api import body_seconds
from katra.brand import ICON_RELS, Brand, Logo
from katra.characters import carries_surrogate
from katra.errors import refusal_line
from katra.json_shape import TOO_MANY_PARTS, holds_too_many_parts

#: The place of the display name in a page's markup. :func:`render` fills it
#: with the escaped name, and :func:`~webapp.login.shown` fills it in the
#: sidebar.
BRAND_PLACEHOLDER = "<!--brand-->"

#: The path of the stored logo.
LOGO_PATH = "/brand/logo"

#: The path of the tab icon of each side in :data:`~katra.brand.ICON_RELS`.
ICON_PATHS = {side: f"/brand/icon-{side}" for side in ICON_RELS}

#: Every template carries this in each inline ``<style>`` and ``<script>`` tag.
#: A block added later without one simply stops running rather than running
#: unauthorised.
NONCE_PLACEHOLDER = "__CSP_NONCE__"

#: The two host spellings a person types, and nothing else. The review app and
#: the sitting app bind loopback, so a request under any other name is a DNS
#: rebind: the browser resolves an attacker's name to 127.0.0.1, no CORS
#: preflight applies, and a write endpoint becomes reachable from any page the
#: operator visits.
#: The ledger these apps write is the record every published quality number
#: rests on (OWASP A01).
LOOPBACK_HOSTS = ["127.0.0.1", "localhost"]

#: Closed on every page, and spelled rather than assumed. None of the three
#: falls back to ``default-src``, so a policy that omits them is open on all
#: three however total the rest of it reads.
_CLOSED = ("base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'")

#: Where the local apps' client scripts live, one file per page.
_STATIC = Path(__file__).resolve().parent / "static"

#: The first-run app's stylesheet. Every local page starts from it, so the
#: pages share one set of colours, controls and type.
WORKSPACE_STYLE = (_STATIC / "workspace.css").read_text(encoding="utf-8")

#: What a script file may be called. Callers name a file in code, so this
#: never sees a request value; it is checked so that it cannot start to.
_SCRIPT_NAME = re.compile(r"[a-z][a-z_]*\.js")


class MissingPlaceholder(RuntimeError):
    """A template and its caller disagree about what the page holds."""


@dataclass(frozen=True)
class Grants:
    """What one page does, and therefore what its policy authorises.

    Declared per page, beside the template it belongs to, rather than written
    out as a policy string each app keeps its own copy of. Three pages shipped
    three copies of one string and a fourth would have shipped a fourth.

    Every field defaults to ``False``. A new page is granted nothing until it
    says what it does, which is the direction a mistake should fail in.
    """

    #: The page runs an inline ``<script>`` block.
    script: bool = False
    #: The page carries an inline ``<style>`` block.
    style: bool = False
    #: The page fetches its own origin. Never anything wider: a local app that
    #: reaches a second origin is doing something this vocabulary cannot say.
    connect: bool = False
    #: The page shows an image that its own origin serves, such as the PNG of
    #: an image Owner File. No ``data:`` or ``blob:`` image, and no other
    #: origin.
    image: bool = False

    def policy(self, nonce: str) -> str:
        """This declaration as a Content-Security-Policy header value."""
        directives = ["default-src 'none'"]
        if self.script:
            directives.append(f"script-src 'nonce-{nonce}'")
        if self.style:
            directives.append(f"style-src 'nonce-{nonce}'")
        if self.connect:
            directives.append("connect-src 'self'")
        if self.image:
            directives.append("img-src 'self'")
        directives.extend(_CLOSED)
        return "; ".join(directives)


@dataclass(frozen=True)
class RenderedPage:
    """A page and the policy that authorises it, built together.

    One value rather than two, so "serve the HTML, forget the header" is
    unspellable rather than merely discouraged.
    """

    html: str
    csp: str


def escape(text: str) -> str:
    """Escape a value for the page's **markup**.

    :func:`html.escape` rather than a hand-rolled replace of ``&<>``: that one
    is right in element text and wrong in an attribute value, so where a value
    goes stops being part of whether the escape is adequate.

    Not for a ``<script>`` block. Nothing decodes HTML entities there, so this
    is the wrong escape and :func:`script_json` is the right one.
    """
    return html.escape(text)


def script_json(value: object) -> str:
    """A value as a JavaScript literal, for a placeholder inside ``<script>``.

    Two things have to be true and neither is HTML escaping. The value has to
    survive as a JavaScript literal, which is what :func:`json.dumps` gives.
    And it must not close the block: a value spelling ``</script>`` ends it and
    the rest of the page parses as HTML, so every ``<`` goes out as
    ``\\u003c``.

    One function for both callers that need it — a small field a template
    interpolates, and the first-run app's whole report payload, which carries a
    submitter's own prose. The payload is the one with an attacker behind it,
    and it is the reason this is not a formality.
    """
    return json.dumps(value).replace("<", "\\u003c")


def client_script(name: str) -> str:
    """One page's client script, read from ``webapp/static``.

    A page's script is authored code rather than a value, so it carries no
    escape and nothing here escapes it. What a submitter or an operator wrote
    never reaches this text: a page's injected values stay in its template, in
    their own ``<script>`` block, where :func:`script_json` still decides how
    each one is spelled. The two blocks share the page's top-level scope, so
    the script reads those values as the globals they are.

    Keeping the code in a file is what lets a reader, a linter and a test read
    it as JavaScript. A script inside a Python string is only ever readable as
    a string, and the only assertion available over one is how it is spelled.

    ``name`` is a file name a caller writes as a literal, never a request
    value. It is checked anyway, so that a name arriving from somewhere else
    cannot leave the directory (OWASP A01).
    """
    if not _SCRIPT_NAME.fullmatch(name):
        raise ValueError(f"{name!r} is not a script file name")
    return (_STATIC / name).read_text(encoding="utf-8")


def client_scripts(*names: str) -> str:
    """The client scripts of one page as one text, in the order a caller names
    them. A script reads the globals of each script before it."""
    return "\n".join(client_script(name) for name in names)


#: The sidebar of every page of the first-run app's workspace. Static markup,
#: so it takes no escape.
SIDEBAR = (Path(__file__).resolve().parent / "sidebar.html").read_text(encoding="utf-8")

#: The place of the mark of the link home in :data:`SIDEBAR`, which
#: :func:`brand_mark` fills.
BRAND_MARK_PLACEHOLDER = "<!--brand_mark-->"

#: The mark of the link home where the brand has no logo: the stack icon.
STACK_ICON = (
    '<svg aria-hidden="true" viewBox="0 0 24 24" width="24" height="24"'
    ' fill="none" stroke="currentColor" stroke-width="1.5">'
    '<path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/></svg>'
)

#: The height of the logo in the sidebar, in pixels.
LOGO_HEIGHT = 32


def brand_mark(brand: Brand) -> str:
    """The mark of the link home in the sidebar: the logo of ``brand``,
    :data:`LOGO_HEIGHT` tall with its ratio and the name as its ``alt``, or
    :data:`STACK_ICON` where the brand has no logo. The stylesheet caps the
    width of the logo, and the logo then keeps its ratio inside the box."""
    logo = brand.logo
    if logo is None:
        return STACK_ICON
    width = max(1, round(LOGO_HEIGHT * logo.width / logo.height))
    return (
        f'<img class="brand-logo" src="{logo_url(LOGO_PATH, logo)}"'
        f' alt="{escape(brand.name)}" width="{width}" height="{LOGO_HEIGHT}">'
    )


#: The script that each sidebar page runs in its head, to set the theme that
#: the reader chose before the page draws.
THEME_SCRIPT = client_script("theme.js")


def logo_url(path: str, logo: Logo) -> str:
    """The URL of ``path``, a path of the logo or of a tab icon, for
    ``logo``. The query holds the start of the digest of the logo, so a new
    logo is a new URL. A browser keeps a tab icon by its URL, apart from the
    HTTP cache, so the ETag alone does not show a new icon."""
    return f"{path}?v={logo.digest[:16]}"


def icon_links(logo: Logo) -> str:
    """The ``<link>`` elements of the tab icons of ``logo``: the 32 px
    icon of the tab and the 180 px icon of a phone's home screen."""
    return "".join(
        f'<link rel="{ICON_RELS[side]}" type="image/png" sizes="{side}x{side}"'
        f' href="{logo_url(path, logo)}">'
        for side, path in ICON_PATHS.items()
    )


def render(
    template: str,
    grants: Grants,
    *,
    brand: Brand | None = None,
    script: str = "",
    **fields: str,
) -> RenderedPage:
    """Fill a page template, and stamp the nonce its policy authorises.

    Substitution is by explicit ``<!--name-->`` replacement rather than
    ``str.format``: the templates contain CSS and JavaScript, which are full of
    braces ``format`` would read as fields.

    Each value in ``fields`` must already carry the escape its position asks
    for — :func:`escape` in markup, :func:`script_json` inside a script block.
    This cannot choose for the caller, because only the template says where a
    placeholder sits.

    ``brand`` is the **Brand** of the app (:func:`brand_of`). Its name fills
    each :data:`BRAND_PLACEHOLDER` of the template with the name in its markup
    escape, after the nonce and before the script and the fields, so a value
    that spells the placeholder stays as its characters. A page script reads
    the name from the ``data-brand`` attribute of the page's ``<body>``. A
    template with a :data:`BRAND_PLACEHOLDER` and no ``brand`` raises, and so
    does a ``brand`` with no :data:`BRAND_PLACEHOLDER`. Where the brand has a
    logo, the page links its tab icons (:func:`icon_links`) at the end of its
    ``<head>``, and the policy allows the images of the page's own origin.

    ``script`` is the page's client code, from :func:`client_scripts`. It fills
    ``<!--script-->`` and takes no escape, for the reason :func:`client_script`
    gives.
    It lands before the fields do, so a template is free to put a placeholder
    inside the code as well as beside it.

    A field whose placeholder the template does not carry **raises**, and so
    does a script. The two disagree about what the page holds, and a page
    served with a value silently dropped is the worse of the two outcomes: the
    first-run app's report page is the whole payload, and an empty one renders
    as a report of nothing rather than as a failure.
    """
    nonce = secrets.token_urlsafe(16)
    page = template.replace(NONCE_PLACEHOLDER, nonce)
    if (brand is None) == (BRAND_PLACEHOLDER in page):
        raise MissingPlaceholder(
            f"the template and the caller disagree on {BRAND_PLACEHOLDER}"
        )
    if brand is not None:
        if page.count("</head>") != 1:
            raise MissingPlaceholder("the template carries no single </head>")
        page = page.replace(BRAND_PLACEHOLDER, escape(brand.name))
    if brand is not None and brand.logo is not None:
        page = page.replace("</head>", icon_links(brand.logo) + "</head>")
        grants = replace(grants, image=True)
    filling = {**({"script": script} if script else {}), **fields}
    for name, value in filling.items():
        placeholder = f"<!--{name}-->"
        if placeholder not in page:
            raise MissingPlaceholder(f"the template carries no {placeholder}")
        page = page.replace(placeholder, value)
    return RenderedPage(html=page, csp=grants.policy(nonce))


def brand_of(request: Request) -> Brand:
    """The **Brand** that the cell of the web app that serves ``request``
    holds. The first call of a request reads the cell and keeps the Brand on
    the request, so each part of one page reads the same Brand, also where a
    save swaps the cell between two parts."""
    if not hasattr(request.state, "brand"):
        request.state.brand = request.app.state.cell.brand
    brand: Brand = request.state.brand
    return brand


def display_name(request: Request) -> str:
    """The display name of the web app that serves ``request``: the name of
    the **Brand** that its cell holds."""
    return brand_of(request).name


def response(page: RenderedPage, status_code: int = 200) -> HTMLResponse:
    """The only way a local app serves HTML, so no page is served bare."""
    return HTMLResponse(
        page.html,
        status_code=status_code,
        headers={"Content-Security-Policy": page.csp},
    )


def is_same_origin(request: Request) -> bool:
    """Whether the browser marked this request as sent from the app's own page.

    The header is browser-set and script cannot spoof it, so this is the check
    every writing endpoint in every local app runs before it does anything. One
    function rather than one line repeated at each endpoint: the header name and
    the accepted value are the whole of the check, and spelled four times they
    are four chances to accept ``same-site`` by typo.

    **Necessary and not sufficient.** See this module's own docstring for the
    other half.

    Callers answer a refusal in their own shape — the first-run app must give
    its form page a ``message`` and the other two raise — so this decides and
    does not respond.
    """
    return request.headers.get("sec-fetch-site") == "same-origin"


def refuse_cross_origin(request: Request) -> None:
    """:func:`is_same_origin`, as the 403 the two eval-side apps answer with.

    They both want the same refusal from every writing endpoint, so the status
    and the sentence live here once rather than at each of the four.
    """
    if not is_same_origin(request):
        raise HTTPException(
            status_code=403, detail="this request did not come from the app's page"
        )


def start_key() -> str:
    """A new start key: the proof that a caller read the terminal of the app.

    The loopback bind admits each process of the computer, whoever its user
    is. The review app and the sitting app each make one key at the start and
    print it inside the URL to open. A page that holds the page token, or that
    links to one, is served only for that key. The key stays valid while the
    app runs, so a reload works.
    """
    return secrets.token_urlsafe(24)


def start_url(host: str, port: int, key: str) -> str:
    """The URL that an app prints at its start, with its start key."""
    return f"http://{host}:{port}/?key={key}"


def require_start_key(request: Request, key: str) -> None:
    """Refuse a page request that does not carry the start key ``key``."""
    sent = request.query_params.get("key", "")
    if not secrets.compare_digest(sent.encode(), key.encode()):
        raise HTTPException(
            status_code=403,
            detail="wrong or missing start key; open the URL that the app"
            " printed at its start",
        )


def json_message(status: int, message: str) -> JSONResponse:
    """A JSON refusal of ``status`` that carries ``message`` for the page to
    show."""
    return JSONResponse({"message": message}, status_code=status)


def invalid_request(errors: Sequence[Mapping[str, Any]]) -> JSONResponse:
    """The ``422`` of a request the schema refuses: each place and its rule in
    one line, and no value that the caller sent."""
    return JSONResponse({"detail": refusal_line(errors)}, status_code=422)


class SecurityHeaders:
    """``nosniff``, ``no-referrer`` and ``no-store`` on every response, and
    ``hsts``, where it is not ``None``, as ``Strict-Transport-Security``
    (ADR 0141).

    Pure ASGI rather than a ``@app.middleware("http")`` function so it cannot
    come between a stream and its client: this only edits the header frame on
    its way out and never touches the body.

    All three are per *response* rather than per page, which is why they are
    here and the policy is not. ``nosniff`` matters most for the responses that
    are not HTML — the first-run app serves prose as ``text/plain``, and content
    sniffing is precisely the mechanism that would let a browser decide
    otherwise. ``no-referrer`` keeps a run id out of the ``Referer`` of anything
    a page's own links reach.

    ``no-store`` says that nothing a local app serves belongs in a cache. A
    page carries the process's own token and its client script inline, so a
    cached copy is a page from a dead process: a reader who restarts the app
    after an upgrade reloads and reads the dead process's code, with a token the new
    process refuses. The responses beside it hold one reader's draft answers,
    which have no business on disk in a browser cache either.

    ``setdefault`` leaves a response that already chose its own value alone.
    """

    def __init__(self, app: ASGIApp, hsts: str | None) -> None:
        self._app = app
        self._hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def _send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault("Cache-Control", "no-store")
                if self._hsts is not None:
                    headers["Strict-Transport-Security"] = self._hsts
            await send(message)

        await self._app(scope, receive, _send)


class BodyUnread(Exception):
    """A write route's body that the app does not read: a body that
    :func:`read_body` or :func:`model_body` refuses."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


async def body_unread(request: Request, exc: BodyUnread) -> JSONResponse:
    return JSONResponse({"message": str(exc)}, status_code=exc.status)


#: The answer to a body that does not arrive in its time.
BODY_LATE = "The request did not arrive in time. Send it again."


async def read_body(
    request: Request, limit: int, media_type: str, refusal: str
) -> bytes:
    """The request's body as bytes. **The one reader of a write route's
    body.** It refuses a media type other than ``media_type`` with a 415 and
    ``refusal``, and a body longer than ``limit`` bytes with a 413, and it
    stops the read at the first byte over the limit. It refuses a body that
    does not arrive in :func:`~katra.api.body_seconds` with a 408, so a slow sender
    cannot hold a body in memory for a long time. Each refusal raises
    :class:`BodyUnread`, which the app answers."""
    sent = request.headers.get("content-type", "").partition(";")[0]
    if sent.strip().lower() != media_type:
        raise BodyUnread(415, refusal)
    data = bytearray()
    try:
        async with asyncio.timeout(body_seconds(limit)):
            async for chunk in request.stream():
                data += chunk
                if len(data) > limit:
                    raise BodyUnread(413, f"This request is at most {limit:,} bytes.")
    except TimeoutError:
        raise BodyUnread(408, BODY_LATE) from None
    return bytes(data)


#: The words of a refused body that holds a surrogate code point
#: (:func:`~katra.characters.carries_surrogate`).
NOT_UNICODE_BODY = (
    "This request holds text that is not valid Unicode: a surrogate code point"
    " (U+D800 to U+DFFF). Send the text again as UTF-8."
)


async def json_body(request: Request, limit: int) -> object:
    """The request's body as JSON (:func:`read_body`), or ``None`` for a body
    that is not JSON. ``None`` is a body that each route's own reader refuses
    as it refuses every other body that is not an object, so a page gets one
    refusal wording.

    A body with too many parts raises :class:`BodyUnread` with a 413 and
    :data:`~katra.json_shape.TOO_MANY_PARTS`, before the parse. A body with a
    surrogate code point in a key or a value raises it with a 400 and
    :data:`NOT_UNICODE_BODY`, before any route reads it.
    """
    data = await read_body(
        request, limit, "application/json", "This request takes a JSON body."
    )
    # In a thread, so that the event loop gets a turn between the steps.
    return await anyio.to_thread.run_sync(_parsed, data)


def _parsed(data: bytes) -> object:
    """The JSON value of ``data``, or the refusal of :func:`json_body`."""
    if holds_too_many_parts(data):
        raise BodyUnread(413, f"This request holds {TOO_MANY_PARTS}.")
    try:
        # A Python call for each number gives the event loop its turns: one
        # body can hold thousands of long numbers, which are slow to convert.
        parsed = json.loads(
            data, parse_int=lambda text: int(text), parse_float=lambda text: float(text)
        )
    except (ValueError, RecursionError):
        return None
    if _holds_surrogate(parsed):
        raise BodyUnread(400, NOT_UNICODE_BODY)
    return parsed


def _holds_surrogate(parsed: object) -> bool:
    """Whether a key or a string of the parsed JSON value ``parsed`` holds a
    surrogate code point. A JSON value is a dict, a list, a string, a number,
    a boolean or ``None``; the walk keeps its own stack, so a deep body
    cannot reach the recursion limit."""
    pending = [parsed]
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            if carries_surrogate(value):
                return True
        elif isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return False


#: The words of a refused body on a route whose page states no rule of its
#: own.
NOT_VALID = "The request is not valid."


#: What a refused body model says: one sentence, or a rule over the parsed
#: body and the refusal.
BodyRefusal = str | Callable[[object, ValidationError], str]

_Model = TypeVar("_Model", bound=BaseModel)


async def model_body(
    request: Request,
    model: type[_Model],
    limit: int,
    refusal: BodyRefusal,
    context: Mapping[str, object] | None = None,
) -> _Model:
    """The request's JSON body (:func:`json_body`) as ``model``, validated
    under ``context``.

    **The one reader of a route's body model.** A body that ``model`` refuses
    raises :class:`BodyUnread` with a 400 and the words of ``refusal``. The
    app answers it as ``{"message": ...}``, as it answers each other body that
    it does not read.
    """
    raw = await json_body(request, limit)
    try:
        return model.model_validate(raw, context=context)
    except ValidationError as refused:
        words = refusal if isinstance(refusal, str) else refusal(raw, refused)
        raise BodyUnread(400, words) from None


def fields_refusal(
    model: type[BaseModel], shape: str, rule: Callable[[ValueError], str]
) -> BodyRefusal:
    """The words of a refused body of ``model``: ``shape`` for a body that is
    not a JSON object, the keys the route takes for a body with another key,
    and ``rule`` for each other refusal.

    Each such model refuses any other key (``extra="forbid"``). The refusal
    names the keys the route takes, never the one sent.
    """

    def refusal(raw: object, refused: ValidationError) -> str:
        if not isinstance(raw, dict):
            return shape
        if not raw.keys() <= model.model_fields.keys():
            taken = ", ".join(model.model_fields)
            return f"This request takes only these fields: {taken}."
        return rule(refused)

    return refusal


#: The most fields of a form body that :func:`form_body` reads.
MAX_FORM_FIELDS = 8


async def form_body(request: Request, limit: int) -> dict[str, str]:
    """The request's ``application/x-www-form-urlencoded`` body
    (:func:`read_body`), with the first value of each of at most
    :data:`MAX_FORM_FIELDS` fields. A provider sends a back-channel logout
    so; no page sends one."""
    data = await read_body(
        request,
        limit,
        "application/x-www-form-urlencoded",
        "This request takes a form body.",
    )
    try:
        fields = parse_qsl(
            data.decode("utf-8"), max_num_fields=MAX_FORM_FIELDS, strict_parsing=False
        )
    except (UnicodeDecodeError, ValueError):
        return {}
    found: dict[str, str] = {}
    for name, value in fields:
        found.setdefault(name, value)
    return found
