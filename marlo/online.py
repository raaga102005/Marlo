"""Block 12, the way in from the internet: a sign-in page in front of the desk. Start it with: streamlit run online.py

Nothing of the desk is served to a browser without a session. The desk itself (approval_desk.py) checks the session
once more before every step, and takes the shop from it.
"""

from html import escape
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs

from starlette.concurrency import run_in_threadpool
from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from marlo import settings
from marlo.logins import LASTS, Logins, WrongLogin
from marlo.records import RecordsUnavailable

COOKIE = "marlo_session"
SIGN_IN = "/sign-in"
# Streamlit's own program files, the same for everyone, and its sign of life for the host. Nothing of a shop.
OPEN = (SIGN_IN, "/_stcore/health", "/favicon.png")
OPEN_FOLDER = "/static/"
LONGEST_FORM = 5_000
LOCAL = ("localhost", "127.0.0.1", "::1")

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in to Marlo</title><style>
body {{ font: 16px/1.5 "Source Sans", system-ui, sans-serif; margin: 0; color: #31333f; background: #fff; }}
main {{ max-width: 22rem; margin: 12vh auto 0; padding: 0 1.25rem; }}
h1 {{ font-size: 1.75rem; margin: 0 0 1.25rem; }}
label {{ display: block; margin: 0 0 1rem; }}
input {{ display: block; box-sizing: border-box; width: 100%; margin-top: .25rem; padding: .6rem .75rem; font: inherit;
  color: inherit; background: #f0f2f6; border: 1px solid #8a8d98; border-radius: .5rem; }}
button {{ font: inherit; font-weight: 600; width: 100%; padding: .65rem; color: #fff; background: #c22f2f; border: 0;
  border-radius: .5rem; cursor: pointer; }}
input:focus, button:focus-visible {{ outline: 3px solid #31333f; outline-offset: 2px; }}
.wrong {{ padding: .75rem 1rem; border-radius: .5rem; background: #ffecec; color: #7d1f1f; }}
.hint {{ color: #5b5e6a; font-size: .9rem; }}
@media (prefers-color-scheme: dark) {{ body {{ color: #fafafa; background: #0e1117; }} input {{ background: #262730; }}
  input:focus, button:focus-visible {{ outline-color: #fafafa; }} .wrong {{ background: #4a1d1f; color: #ffdede; }}
  .hint {{ color: #a9acb8; }} }}
</style></head><body><main><h1>Sign in to Marlo</h1>{said}
<form method="post" action="/sign-in">
<label>Username<input name="username" autocomplete="username" autocapitalize="none" required autofocus></label>
<label>Password<input name="password" type="password" autocomplete="current-password" required></label>
<button>Sign in</button></form>
<p class="hint">Forgot your password? Ask whoever set up Marlo for your shop.</p></main></body></html>"""


def _page(said: str = "", status: int = 200) -> HTMLResponse:
    box = f'<p class="wrong" role="alert">{escape(said)}</p>' if said else ""
    return HTMLResponse(PAGE.format(said=box), status, headers={
        "Cache-Control": "no-store", "Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                                   "frame-ancestors 'none'; base-uri 'none'"})


def token_in(cookies: str | None) -> str | None:
    try:
        found = SimpleCookie(cookies or "").get(COOKIE)
    except CookieError:
        return None
    return found and found.value


def session_token() -> str | None:
    """For the desk: what the browser on the other side of this page sent."""
    from streamlit import context
    return context.cookies.get(COOKIE)


def _encrypted(request: HTTPConnection) -> bool:
    """Hosts end the encryption in front of Marlo, and say so in this header."""
    return request.url.scheme in ("https", "wss") or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"


def _sign_in(username: str, password: str, old: str | None) -> str:
    with Logins(settings.database()) as door:
        token = door.sign_in(username, password)
        if old:  # so that another window cannot go on as the person who was here before
            door.sign_out(old)
        return token


def _known(token: str | None) -> bool:
    if not token:
        return False
    with Logins(settings.database()) as door:
        return door.who(token) is not None


async def show(request: Request) -> Response:
    return _page()


async def sign_in(request: Request) -> Response:
    if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
        return _page("Sign in on this page.", 403)  # another website filled in the form
    if not _encrypted(request) and request.url.hostname not in LOCAL:
        return _page("This address is not encrypted, so your password would not be safe. Open it with https://", 400)
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > LONGEST_FORM:
            return _page("That is too long.", 413)
    form = parse_qs(body.decode("utf-8", errors="replace"))
    username, password = (form.get(name, [""])[0] for name in ("username", "password"))
    try:
        token = await run_in_threadpool(_sign_in, username, password, token_in(request.headers.get("cookie")))
    except WrongLogin as e:
        return _page(str(e), 401)
    except RecordsUnavailable:
        return _page("Marlo cannot reach its records now. Try again in a minute.", 503)
    answer = RedirectResponse("/", 303, headers={"Cache-Control": "no-store"})
    answer.set_cookie(COOKIE, token, max_age=int(LASTS.total_seconds()), path="/", httponly=True, samesite="lax",
                      secure=_encrypted(request))
    return answer


class Gate:
    """In front of everything Streamlit serves, its live connection too."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        path = scope["path"]
        if path in OPEN or path.startswith(OPEN_FOLDER) and ".." not in path:
            return await self.app(scope, receive, send)
        try:
            known = await run_in_threadpool(_known, token_in(HTTPConnection(scope).headers.get("cookie")))
        except RecordsUnavailable:
            known = None
        if known:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        if known is None:
            answer = PlainTextResponse("Marlo cannot reach its records now. Try again in a minute.", 503)
        elif path == "/" and scope["method"] in ("GET", "HEAD"):
            answer = RedirectResponse(SIGN_IN, 303, headers={"Cache-Control": "no-store"})
        else:
            answer = PlainTextResponse("Sign in first.", 401)
        await answer(scope, receive, send)


ROUTES = [Route(SIGN_IN, show, methods=["GET"]), Route(SIGN_IN, sign_in, methods=["POST"])]
