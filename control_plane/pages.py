"""The screens. Every number on them is read from the API by the browser."""

import mimetypes
import time
from html import escape
from pathlib import Path
from string import Template

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

WEB = Path(__file__).parent / "web"
# Some Windows computers have a wrong type for .js, and a browser may then refuse the file.
mimetypes.add_type("text/javascript", ".js")

router = APIRouter(include_in_schema=False)

MENU = (
    ("/", "Dashboard"),
    ("/refund-agent", "Refund agent"),
    ("/traces", "Traces"),
    ("/prompts", "Prompts and evals"),
    ("/playground", "Playground"),
    ("/teams", "Teams"),
)
HEADERS = {
    # Only our own files may run, so a script inside a question or an answer cannot.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self';"
        " img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}
# Changes at each start, so a browser never mixes a new page with an old script.
STARTED = int(time.time())


def page(address: str, title: str, name: str) -> HTMLResponse:
    """Puts web/<name>.html into the shared layout. "address" is the menu entry to mark."""
    links = []
    for link, text in MENU:
        mark = ' aria-current="page"' if link == address else ""
        links.append(f'<a href="{link}"{mark}>{escape(text)}</a>')
    layout = Template((WEB / "layout.html").read_text(encoding="utf-8"))
    body = (WEB / f"{name}.html").read_text(encoding="utf-8")
    own_key = (WEB / "own_key.html").read_text(encoding="utf-8")
    html = layout.substitute(
        title=escape(title),
        menu="\n".join(links),
        body=body.replace("<!-- own key -->", own_key),
        name=name,
        started=STARTED,
    )
    return HTMLResponse(html, headers=HEADERS)


@router.get("/")
def dashboard():
    return page("/", "Dashboard", "dashboard")


@router.get("/refund-agent")
def refund_agent():
    return page("/refund-agent", "Refund agent", "refund_agent")


@router.get("/traces")
def traces():
    return page("/traces", "Traces", "traces")


@router.get("/traces/{trace_id}")
def one_trace(trace_id: str):
    # The browser reads the ID from its own address.
    return page("/traces", "One trace", "trace")


@router.get("/prompts")
def prompts():
    return page("/prompts", "Prompts and evals", "prompts")


@router.get("/playground")
def playground():
    return page("/playground", "Playground", "playground")


@router.get("/teams")
def teams():
    return page("/teams", "Teams", "teams")
