"""Shared web helpers: app context, templates, auth, cross-site checks, form parsing, file and error responses."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from fastapi import Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from jinja2 import Undefined, pass_context
from markupsafe import Markup
from starlette.datastructures import FormData

from . import __version__, render
from .config import ConfigError, Settings
from .index import Index
from .snapshot import SnapshotRunner
from .vault import Vault, VaultError

TEMPLATES = Path(__file__).parent / "templates"
STATIC = Path(__file__).parent / "static"
COOKIE = "fleet_token"

# One request may carry two 25 MB attachments plus form fields; nothing legitimate is larger.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_REQUEST_BYTES = 64 * 1024 * 1024

# Classic HTML pages only (the optional SPA in FLEET_UI_DIR ships its own policy).
PAGE_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
# Files that came from users are never allowed to script, frame or load anything.
FILE_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


class Ctx:
    """Everything the routes need; lives on app.state.ctx."""

    def __init__(self, settings: Settings):
        self.settings = settings
        try:
            self.vault = Vault(settings.check_vault())
        except ConfigError as e:
            raise VaultError(str(e)) from None
        self.index = Index(self.vault, settings.db)
        self.runner = SnapshotRunner(settings.tool, settings.snapshot_timeout)
        self.limiter = AuthLimiter()


def ctx(request: Request) -> Ctx:
    return request.app.state.ctx


# ---- templates -------------------------------------------------------------------------------

templates = Jinja2Templates(directory=str(TEMPLATES))
env = templates.env
env.globals["app_version"] = __version__
env.globals["now"] = lambda: dt.datetime.now()
# Blackbox log analysis is not part of this app: the pages link to the hosted PIDtuna instead.
BLACKBOX_URL = "https://manwe-777.github.io/pid-tuna/"
BLACKBOX_CREDIT = "PIDtuna by Manwe-777"
env.globals["blackbox_url"] = BLACKBOX_URL
env.globals["blackbox_credit"] = BLACKBOX_CREDIT


def _money(v: Any) -> str:
    if v is None or v == "" or isinstance(v, Undefined):
        return "—"
    try:
        return f"${float(v):,.2f}"
    except (TypeError, ValueError):
        return str(v)


def _age(ts: dt.datetime | dt.date | str | None) -> str:
    if ts is None or ts == "":
        return "never"
    if isinstance(ts, str):
        try:
            ts = dt.datetime.fromisoformat(ts.replace("_", "T") if "T" not in ts and " " not in ts and len(ts) > 10 else ts)
        except ValueError:
            return ts
    if isinstance(ts, dt.date) and not isinstance(ts, dt.datetime):
        ts = dt.datetime.combine(ts, dt.time())
    delta = dt.datetime.now() - ts
    s = int(delta.total_seconds())
    if s < 0:
        return "in the future"
    if s < 3600:
        return f"{max(s // 60, 0)} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    d = s // 86400
    if d < 60:
        return f"{d} d ago"
    return f"{d // 30} mo ago"


def _badge(status: str) -> str:
    m = {
        "installed": "ok", "in_stock": "ok", "active": "ok", "closed": "ok", "ok": "ok", "ready": "ok", "green": "ok",
        "ordered": "warn", "waiting_parts": "warn", "storage": "info", "diagnosing": "warn", "repairing": "warn",
        "testing": "info", "open": "bad", "damaged": "bad", "retired": "muted", "wontfix": "muted", "wishlist": "muted",
        "used": "muted", "returned": "muted", "crash": "bad", "drop": "bad", "failsafe": "bad", "red": "bad",
        "yellow": "warn", "info": "info", "not-ready": "bad", "unrecorded": "warn",
    }
    return m.get(str(status), "muted")


@pass_context
def _md(context, text: str) -> Markup:
    targets = context.get("wikilinks") or {}
    return Markup(render.render_markdown(text or "", targets))


@pass_context
def _mdi(context, text: str) -> Markup:
    targets = context.get("wikilinks") or {}
    return Markup(render.render_inline(text or "", targets))


def http_url(value: Any) -> str:
    """The value if it is an http(s) URL, else ''. Templates use it so no other scheme ever becomes an href."""
    s = str(value or "").strip()
    return s if s.lower().startswith(("http://", "https://")) else ""


env.filters["money"] = _money
env.filters["age"] = _age
env.filters["badge"] = _badge
env.filters["md"] = _md
env.filters["mdi"] = _mdi
def _filesize(n: Any) -> str:
    """Bytes as a short human size; anything that is not a number (hand-edited metadata) prints as nothing."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ""
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} kB"
    return f"{n} B"


env.filters["http_url"] = http_url
env.filters["filesize"] = _filesize
env.filters["urlq"] = lambda s: quote(str(s), safe="")
env.filters["tojson_pretty"] = lambda o: json.dumps(o, indent=2, default=str)


def page(request: Request, name: str, code: int = 200, **kw) -> HTMLResponse:
    c = ctx(request)
    if "wikilinks" not in kw or "drones" not in kw:
        try:
            kw.setdefault("wikilinks", c.vault.wikilink_targets())
            kw.setdefault("drones", c.vault.drones())
        except VaultError:   # a broken fleet.json must still let the error page render
            kw.setdefault("wikilinks", {})
            kw.setdefault("drones", [])
    kw.setdefault("settings", c.settings)
    kw.setdefault("authed", token_ok(request, c.settings.token))   # vault details only for signed-in users
    kw.setdefault("flash", request.query_params.get("flash"))
    kw.setdefault("usb", None)
    return templates.TemplateResponse(request, name, kw, status_code=code,
                                      headers={"Content-Security-Policy": PAGE_CSP})


def fragment(request: Request, name: str, code: int = 200, **kw) -> HTMLResponse:
    return page(request, name, code, **kw)


def is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def wants_json(request: Request) -> bool:
    return request.url.path.startswith("/api/") or "application/json" in request.headers.get("accept", "") and not is_htmx(request)


def safe_next(url: Any, default: str = "/") -> str:
    """A same-site path to redirect to, or `default`. Never an absolute or scheme-relative URL."""
    s = str(url or "")
    if not s.startswith("/") or s.startswith("//") or "\\" in s or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in s):
        return default
    return s


def referer_path(request: Request, default: str = "/") -> str:
    """Path (+query) of a same-host Referer, else `default`."""
    ref = request.headers.get("referer") or ""
    try:
        u = urlsplit(ref)
    except ValueError:
        return default
    if not ref or _netloc(u.netloc) != _netloc(request.headers.get("host", "")):
        return default
    return safe_next(u.path + ("?" + u.query if u.query else ""), default)


def redirect(url: str, flash: str | None = None, status: int = 303) -> RedirectResponse:
    if flash:
        url, _, anchor = url.partition("#")   # the flash goes in the query, which sits before any #anchor
        url += ("&" if "?" in url else "?") + "flash=" + quote(flash)
        if anchor:
            url += "#" + anchor
    return RedirectResponse(url, status_code=status)


async def form(request: Request) -> dict[str, Any]:
    """Form fields or JSON body as a plain dict (lists for repeated keys)."""
    ctype = request.headers.get("content-type", "")
    if "application/json" in ctype:
        try:
            data = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return {}
        return data if isinstance(data, dict) else {}
    try:
        f = await request.form()
    except VaultError:
        raise
    except Exception:  # noqa: BLE001 — malformed body
        return {}
    out: dict[str, Any] = {}
    for k in f.keys():
        vals = f.getlist(k)
        out[k] = vals if len(vals) > 1 else vals[0]
    return out


async def multipart(request: Request) -> FormData:
    """The parsed form with its uploaded files (a malformed body is a 400 from Starlette)."""
    return await request.form()


# How write routes get their input. Reading the request body is the only part of a write that needs
# the event loop, so it happens in these dependencies; the route itself is a plain `def`, which FastAPI
# runs in a worker thread. The vault's file IO and git subprocesses therefore never block the loop, and
# each request does its whole read-modify-write-commit on one thread, as the vault's re-entrant lock expects.
# Uploads are read with `up.file.read(limit + 1)` (blocking is fine on a worker thread).
Fields = Annotated[dict[str, Any], Depends(form)]
Multipart = Annotated[FormData, Depends(multipart)]


def error_response(request: Request, exc: VaultError | Exception, status: int | None = None) -> Response:
    status = status or getattr(exc, "status", 500)
    msg = str(exc) or exc.__class__.__name__
    if wants_json(request):
        return JSONResponse({"error": msg, "status": status}, status_code=status)
    rel = getattr(exc, "rel", None)
    if is_htmx(request):
        return fragment(request, "_error.html", status, message=msg, dirty_rel=rel)
    return page(request, "error.html", status, message=msg, dirty_rel=rel)


def refuse(request: Request, status: int, message: str, headers: dict | None = None) -> Response:
    """A refusal that needs nothing from the vault (used by the middleware)."""
    if wants_json(request):
        return JSONResponse({"error": message, "status": status}, status_code=status, headers=headers)
    return Response(message + "\n", status_code=status, media_type="text/plain; charset=utf-8", headers=headers)


# ---- user files ----------------------------------------------------------------------------------

# Fixed map: only these are ever rendered by the browser. Everything else is a download.
INLINE_MEDIA = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".avif": "image/avif", ".pdf": "application/pdf",
}


def user_file_response(path: Path, filename: str | None = None, media: str | None = None) -> FileResponse:
    """Serve a file that came from a user: never sniffed, never trusted to be HTML.

    `media` (from a caller's own fixed map) is shown inline; otherwise images and PDFs are inline and
    anything else is sent as a download."""
    media = media or INLINE_MEDIA.get(path.suffix.lower())
    headers = {"X-Content-Type-Options": "nosniff"}
    if media != "application/pdf":   # browsers' built-in PDF viewers do not work inside a CSP sandbox
        headers["Content-Security-Policy"] = FILE_CSP
    return FileResponse(path, media_type=media or "application/octet-stream", filename=filename or path.name,
                        content_disposition_type="inline" if media else "attachment", headers=headers)


# ---- auth ---------------------------------------------------------------------------------------

EXEMPT_PATHS = frozenset({"/login", "/healthz"})
EXEMPT_PREFIXES = ("/static/",)
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def is_exempt(path: str) -> bool:
    """Reachable without the token: the login page, the health probe and the app's own static assets."""
    if path in EXEMPT_PATHS:
        return True
    return path.startswith(EXEMPT_PREFIXES) and ".." not in path.split("/")


def session_value(token: str) -> str:
    """What the login cookie holds: derived from the token, so a leaked cookie does not reveal it."""
    return hmac.new(token.encode("utf-8"), b"fleet-app session cookie v1", hashlib.sha256).hexdigest()


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def presented_credentials(request: Request) -> bool:
    """True when the request tries to authenticate (cookie, bearer or header), rightly or wrongly."""
    return bool(request.cookies.get(COOKIE) or request.headers.get("authorization") or request.headers.get("x-fleet-token"))


def token_ok(request: Request, token: str | None) -> bool:
    if not token:
        return True
    cookie = request.cookies.get(COOKIE, "")
    if cookie and _same(cookie, session_value(token)):
        return True
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer ") and _same(auth[7:].strip(), token):
        return True
    hdr = request.headers.get("x-fleet-token", "")
    return bool(hdr) and _same(hdr, token)


def client_id(request: Request) -> str:
    return request.client.host if request.client else "unknown"


class AuthLimiter:
    """Slows token guessing: after `limit` wrong tokens from one address within `window` seconds,
    every further attempt from it is refused until the window has passed."""

    def __init__(self, limit: int = 10, window: float = 60.0):
        self.limit, self.window = limit, window
        self._fails: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def retry_after(self, who: str) -> int:
        """Seconds until `who` may try again; 0 when not limited."""
        now = time.monotonic()
        with self._lock:
            q = self._fails.get(who)
            if not q:
                return 0
            while q and now - q[0] > self.window:
                q.popleft()
            if not q:
                del self._fails[who]
                return 0
            return max(1, int(self.window - (now - q[0])) + 1) if len(q) >= self.limit else 0

    def failure(self, who: str) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._fails) > 10000:   # bound memory under a spray from many addresses
                self._fails = {k: q for k, q in self._fails.items() if q and now - q[-1] <= self.window}
            self._fails.setdefault(who, deque(maxlen=self.limit)).append(now)

    def success(self, who: str) -> None:
        with self._lock:
            self._fails.pop(who, None)


# ---- cross-site request check -------------------------------------------------------------------

def _netloc(value: str) -> str:
    """host[:port], lower-cased, without a default port, for comparing Origin with Host."""
    v = (value or "").strip().lower()
    for suffix in (":80", ":443"):
        if v.endswith(suffix) and not v.endswith("]"):
            v = v[: -len(suffix)]
    return v


def _url_netloc(url: str) -> str | None:
    try:
        u = urlsplit(url)
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.netloc or "@" in u.netloc:
        return None
    return _netloc(u.netloc)


def cross_site_reason(request: Request, base_url: str | None = None) -> str | None:
    """Why a state-changing request must be refused as cross-site, or None when it may proceed.

    Browsers attach Origin (and, on secure origins, Sec-Fetch-Site) to every cross-site POST, so a
    request whose Origin is not this app is refused whether or not a token is configured. Clients
    that send neither header (curl, the MCP server, scripts) are not browsers being tricked and pass;
    they still need the token when one is set."""
    if request.method not in UNSAFE_METHODS:
        return None
    h = request.headers
    allowed = {_netloc(h.get("host", ""))}
    if base_url and (b := _url_netloc(base_url)):
        allowed.add(b)
    allowed.discard("")
    site = h.get("sec-fetch-site", "").strip().lower()
    if site == "cross-site":
        return "cross-site request refused (Sec-Fetch-Site: cross-site)"
    origin = h.get("origin")
    if origin is not None:
        if _url_netloc(origin.strip()) not in allowed:
            return f"cross-site request refused (Origin {origin.strip()[:100]!r} is not this app)"
        return None
    if site == "same-site":
        return "cross-site request refused (Sec-Fetch-Site: same-site without an Origin)"
    referer = h.get("referer")
    if referer and not site and _url_netloc(referer) not in allowed:
        return "cross-site request refused (Referer is not this app)"
    return None


def network_address(host: Any) -> bool:
    """True when `host` is an IP address that is not loopback (the request arrived over the network)."""
    try:
        ip = ipaddress.ip_address(str(host).strip("[]"))
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)   # ::ffff:127.0.0.1 on a dual-stack socket
    return not (mapped or ip).is_loopback


def base_url(request: Request) -> str:
    s = ctx(request).settings
    if s.base_url:
        return s.base_url.rstrip("/")
    return str(request.base_url).rstrip("/")
