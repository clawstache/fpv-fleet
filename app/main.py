"""FastAPI application factory and entry point.

Run:  python -m app                          (configured from the environment; see the README)
  or: uvicorn app.main:app --port 8787       (same environment; `app` is built on first use)
"""
from __future__ import annotations

import re
import logging
import os
from pathlib import Path
from html import escape
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import ConfigError, Settings
from .routes import api, batteries, dashboard, docs, drones, flights, parts, repairs, snapshot
from . import web
from .vault import VaultError
from .web import (COOKIE, STATIC, Ctx, client_id, cross_site_reason, error_response, is_exempt,
                  network_address, presented_credentials, redirect, refuse, token_ok, wants_json)

log = logging.getLogger("fleet-app")
MAX_REQUEST_BYTES = web.MAX_REQUEST_BYTES   # module-level so deployments (and tests) can lower it before create_app()

NO_TOKEN_REFUSAL = ("This fleet-app has no token and was reached over the network. Set FLEET_TOKEN to require a "
                    "login, or FLEET_ALLOW_NO_TOKEN=1 to serve a trusted network without one.")


class BodyLimit:
    """Stops reading a request body once it passes `limit` bytes, so an upload cannot fill the disk
    before the per-file checks run. Pure ASGI: it counts the bytes as they arrive, tells the app the
    client went away, and answers 413 itself."""

    def __init__(self, app, limit: int = web.MAX_REQUEST_BYTES):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = dict(scope.get("headers") or []).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > self.limit:
            return await self._refuse(send)
        seen, over, started = 0, False, False

        async def counted():
            nonlocal seen, over
            if over:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body") or b"")
                if seen > self.limit:
                    over = True
                    return {"type": "http.disconnect"}
            return message

        async def tracked(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted, tracked)
        except Exception:
            if not over:
                raise
        if over and not started:
            await self._refuse(send)

    async def _refuse(self, send):
        body = ('{"error": "request body larger than %d MB", "status": 413}' % (self.limit // (1024 * 1024))).encode()
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": body})


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    ui = os.environ.get('FLEET_UI_DIR')
    app = FastAPI(title="FPV Fleet Manager", docs_url=None if ui else '/api/docs', redoc_url=None, openapi_url="/api/openapi.json", lifespan=_lifespan)
    app.state.settings = settings
    app.state.ctx = Ctx(settings)
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

    from fastapi.responses import FileResponse, HTMLResponse
    from fastapi import HTTPException

    public_assets: set[str] = set()
    if ui:
        root = Path(ui).resolve(strict=True)
        # Only compiled UI assets are public so the React login can load. Vault routes stay protected.
        public_assets = {'/' + str(p.relative_to(root)) for p in (root / 'assets').glob('*')
                         if p.is_file() and not p.is_symlink() and p.suffix in {'.js', '.css'}}
        bootstrap = {'registerSW.js', 'sw.js', 'manifest.webmanifest', 'icon.svg', 'pidtuna-wordmark.svg', 'tunawaves.svg'}
        public_assets.update('/' + p.name for p in root.iterdir() if p.is_file() and not p.is_symlink()
                             and (p.name in bootstrap or re.fullmatch(r'workbox-[\w-]+\.js', p.name)))
        if not (root / 'index.html').is_file():
            raise ValueError('FLEET_UI_DIR must contain index.html')

        @app.get('/', include_in_schema=False)
        def ui_index():
            return FileResponse(root / 'index.html', headers={'Cache-Control': 'no-cache'})

        @app.get('/api/docs', include_in_schema=False)
        def offline_docs():
            paths = app.openapi()['paths']
            rows = ''.join(f'<li>{escape(method.upper())} <code>{escape(path)}</code></li>'
                           for path, methods in paths.items() if path.startswith('/api/') for method in methods)
            return HTMLResponse('<h1>Fleet HTTP API</h1><a href="/api/openapi.json">OpenAPI schema</a><ul>' + rows + '</ul>')

        @app.get('/login', include_in_schema=False)
        def ui_login():
            return ui_index() if settings.token else redirect('/')

    for r in (dashboard, drones, docs, repairs, parts, batteries, flights, snapshot):
        app.include_router(r.router)
        app.include_router(r.router, prefix='/classic', include_in_schema=False)
    app.include_router(api.router)

    if ui:
        @app.get('/{path:path}', include_in_schema=False)
        def ui_file(path: str):
            if path.split('/')[0] in {'api', 'classic', 'photos', 'static', 'qr'} or any(s.startswith('.') for s in path.split('/')):
                raise HTTPException(404)
            file = (root / path).resolve()
            if not file.is_relative_to(root):
                raise HTTPException(404)
            if file.is_file():
                hashed = re.fullmatch(r'assets/[^/]+-[A-Za-z0-9_-]{8,}\.[A-Za-z0-9]+', path)
                cache = 'public, max-age=31536000, immutable' if hashed else 'no-cache'
                return FileResponse(file, headers={'Cache-Control': cache})
            if '.' in path or path.startswith(('assets/', 'source/')):
                raise HTTPException(404)
            return ui_index()

    @app.middleware("http")
    async def guard(request: Request, call_next):
        s: Settings = request.app.state.settings
        c: Ctx = request.app.state.ctx
        path = request.url.path
        # 1. No token and no explicit opt-out: only loopback is served, however the server was started.
        if not s.token and not s.allow_no_token and network_address((request.scope.get("server") or ("",))[0]):
            return _secure(refuse(request, 403, NO_TOKEN_REFUSAL))
        # 2. Cross-site writes are refused with or without a token.
        if (why := cross_site_reason(request, s.base_url)):
            return _secure(refuse(request, 403, why))
        # 3. Token.
        if s.token and path not in public_assets and not is_exempt(path):
            who = client_id(request)
            if presented_credentials(request) and (wait := c.limiter.retry_after(who)):
                return _secure(refuse(request, 429, "too many wrong tokens; try again later", {"Retry-After": str(wait)}))
            if not token_ok(request, s.token):
                if presented_credentials(request):
                    c.limiter.failure(who)
                if path.startswith("/api/"):
                    return _secure(refuse(request, 401, "unauthorized", {'Cache-Control': 'no-store'}))
                nxt = path + ("?" + str(request.url.query) if request.url.query else "")
                r = redirect("/login?next=" + quote(nxt, safe="/"))
                if request.cookies.get(COOKIE):
                    r.delete_cookie(COOKIE)   # a stale cookie would otherwise count as a wrong token on every page
                return _secure(r)
        response = await call_next(request)
        if path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return _secure(response)

    app.add_middleware(BodyLimit, limit=MAX_REQUEST_BYTES)
    if settings.allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    # Plain `def` handlers run in a worker thread: the error page reads the vault (drone list, wikilinks).
    @app.exception_handler(VaultError)
    def vault_error(request: Request, exc: VaultError):
        return error_response(request, exc)

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException):
        if wants_json(request):
            return refuse(request, exc.status_code, str(exc.detail))
        return error_response(request, Exception(exc.detail or "error"), exc.status_code)

    @app.exception_handler(RequestValidationError)
    def validation_error(request: Request, exc: RequestValidationError):
        return error_response(request, Exception(f"bad request: {exc.errors()[0].get('msg', '')}"), 400)

    return app


def _secure(response):
    """Headers every response gets: no MIME sniffing, no framing by other sites, no referrer leaks."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


@asynccontextmanager
async def _lifespan(app: FastAPI):
    c: Ctx = app.state.ctx
    try:
        await run_in_threadpool(c.index.ensure)
    except Exception as e:  # noqa: BLE001 — index is a cache; never block start-up
        log.warning("index rebuild failed: %s", e)
    s = c.settings
    log.info("vault %s (git=%s) tool=%s token=%s", c.vault.path, c.vault.is_git, s.tool or "none", "set" if s.token else "none")
    if not s.token:
        log.warning("no FLEET_TOKEN: %s", "serving the network without a login (FLEET_ALLOW_NO_TOKEN=1)" if s.allow_no_token
                    else "only loopback clients are served")
    yield


def __getattr__(name: str):
    """`app.main:app` for ASGI servers, built on first access so importing this module needs no vault."""
    if name != "app":
        raise AttributeError(name)
    try:
        instance = create_app()
    except (ConfigError, VaultError) as e:
        raise SystemExit(f"fleet-app: {e}") from None
    globals()["app"] = instance
    return instance
