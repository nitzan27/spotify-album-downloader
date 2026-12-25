"""One shared password in front of the whole site (SITE_PASSWORD).

Separate from the per-friend Spotify login (web/spotify_auth.py): this decides
who may use the site at all. The cookie holds only an expiry time and a
signature keyed by the password, so nothing is stored server-side, a restart
logs nobody out, and changing the password locks everyone out at once.
"""

import hashlib
import hmac
import os
import time
from urllib.parse import parse_qs

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")
# Render sets RENDER=true on every service. A deployed site with no password
# stays closed rather than silently open to anyone with the URL.
_IS_DEPLOYED = bool(os.environ.get("RENDER"))

COOKIE_NAME = "site_access"
COOKIE_TTL_SECONDS = 30 * 24 * 60 * 60
LOGIN_PATH = "/site-login"
# /healthz: Render's health check. /privacy: Spotify's reviewers must reach it.
_OPEN_PATHS = {"/healthz", "/privacy"}

# Site-wide, not per address: behind Render's proxy the client address comes
# from a header the client can forge. Existing cookies keep working meanwhile.
_MAX_FAILURES = 20
_FAILURE_WINDOW_SECONDS = 5 * 60
_MAX_BODY_BYTES = 4096
_failures: list[float] = []


def is_https(request: Request) -> bool:
    """Render terminates TLS, so the app itself only ever sees plain http."""
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    return (forwarded or request.url.scheme) == "https"


def _sign(expires: str) -> str:
    key = hashlib.sha256(SITE_PASSWORD.encode()).digest()
    return hmac.new(key, f"site-access:{expires}".encode(), hashlib.sha256).hexdigest()


def _has_access(request: Request) -> bool:
    expires, _, signature = request.cookies.get(COOKIE_NAME, "").partition(".")
    if not (expires.isascii() and expires.isdigit() and signature.isascii()):
        return False
    return hmac.compare_digest(signature, _sign(expires)) and int(expires) > time.time()


def _page(message: str, status_code: int, form: bool = True) -> HTMLResponse:
    fields = (
        '<input type="password" name="password" aria-label="Password" placeholder="Password" '
        'autocomplete="current-password" autofocus required><button>Enter</button>'
    )
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Password required</title><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#121212;color:#fff;font-family:system-ui,sans-serif}}
form{{display:grid;gap:.75rem;width:min(20rem,85vw)}}p{{margin:0;color:#b3b3b3}}
input,button{{font:inherit;padding:.7rem;border-radius:6px;border:1px solid #555}}
input{{background:#181818;color:#fff}}button{{background:#1db954;color:#000;border:0;font-weight:600;cursor:pointer}}
</style></head><body><form method="post" action="{LOGIN_PATH}"><p>{message}</p>{fields if form else ""}</form></body></html>""",
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


async def _login(request: Request) -> Response:
    now = time.time()
    _failures[:] = [t for t in _failures if t > now - _FAILURE_WINDOW_SECONDS]
    if len(_failures) >= _MAX_FAILURES:
        return _page("Too many wrong passwords. Try again in a few minutes.", 429)

    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > _MAX_BODY_BYTES:
            return _page("That password is too long.", 413)
    password = parse_qs(body.decode("utf-8", "replace")).get("password", [""])[0]
    if not hmac.compare_digest(password.encode(), SITE_PASSWORD.encode()):
        _failures.append(now)
        return _page("Wrong password. Try again.", 401)

    expires = str(int(now) + COOKIE_TTL_SECONDS)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        COOKIE_NAME,
        f"{expires}.{_sign(expires)}",
        max_age=COOKIE_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https(request),
    )
    return response


async def require_site_password(request: Request, call_next) -> Response:
    """HTTP middleware covering every route, including /assets and /debug/*."""
    if request.url.path in _OPEN_PATHS:
        return await call_next(request)
    if not SITE_PASSWORD:
        if _IS_DEPLOYED:
            return _page("This site is locked: its owner needs to set SITE_PASSWORD.", 503, form=False)
        return await call_next(request)
    if request.url.path == LOGIN_PATH and request.method == "POST":
        return await _login(request)
    if _has_access(request):
        return await call_next(request)
    if "text/html" in request.headers.get("accept", ""):
        return _page("Enter the site password to continue.", 401)
    return JSONResponse({"detail": "Site password required - reload the page."}, status_code=401)
