import logging
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import loot, routes_admin, routes_core, routes_raids
from .config import get_settings
from .db import init_engine
from .deps import NeedLogin, back, csrf_check, flash, render

CSP = (
    "default-src 'self'; img-src 'self' data: https:; "
    "script-src 'self' https://foreverdb.net; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; connect-src 'self' https://foreverdb.net; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self' https://discord.com"
)


def create_app(background: bool = True) -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=logging.INFO)
    secret = settings.secret_key
    if not secret:
        if not settings.dev_login:
            raise RuntimeError("SECRET_KEY est vide : renseignez-le dans le .env.")
        secret = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_engine()
        stop = threading.Event()
        if background:
            loot.start_background_sync(stop)
        yield
        stop.set()

    app = FastAPI(title=settings.site_name, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(csrf_check)])
    app.add_middleware(SessionMiddleware, secret_key=secret, session_cookie="srplus", same_site="lax",
                       https_only=settings.cookie_secure, max_age=60 * 60 * 24 * 30)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
    app.include_router(routes_core.router)
    app.include_router(routes_raids.router)
    app.include_router(routes_admin.router)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return PlainTextResponse("ok")

    @app.exception_handler(NeedLogin)
    async def need_login(request: Request, exc: NeedLogin):
        flash(request, "Connectez-vous pour accéder à cette page.", "warn")
        return back("/")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        messages = {403: "Accès refusé", 404: "Page introuvable"}
        detail = exc.detail if isinstance(exc.detail, str) and exc.detail not in ("Not Found", "Forbidden") else ""
        return render(request, "error.html", None, status_code=exc.status_code, code=exc.status_code,
                      title=messages.get(exc.status_code, "Erreur"), detail=detail)

    return app


app = create_app()
