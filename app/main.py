import logging
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import DataError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import (
    discord_bot,
    loot,
    notify,
    routes_admin,
    routes_core,
    routes_discord,
    routes_insights,
    routes_raids,
    routes_schedules,
    routes_types,
    schedules,
)
from .config import get_settings
from .db import init_engine
from .deps import NeedLogin, back, csrf_check, flash, render
from .i18n import t


def content_security_policy(tooltips: bool) -> str:
    third_party = " https://foreverdb.net" if tooltips else ""
    return (
        "default-src 'self'; img-src 'self' data: https:; object-src 'none'; "
        f"script-src 'self'{third_party}; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        f"font-src 'self' https://fonts.gstatic.com; connect-src 'self'{third_party}; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )


def create_app(background: bool = True) -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=logging.INFO)
    if errors := settings.startup_errors():
        raise RuntimeError("Configuration refusée — " + " ".join(errors))
    secret = settings.secret_key or secrets.token_urlsafe(32)
    csp = content_security_policy(settings.foreverdb_tooltips)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_engine()
        stop = threading.Event()
        if background:
            loot.start_background_sync(stop)
            notify.start_reminder_loop(stop)
            schedules.start_loop(stop)  # planning automatique : tourne même sans bot Discord
            if discord_bot.ready():
                discord_bot.later(discord_bot.register_commands)
        yield
        stop.set()

    app = FastAPI(title=settings.site_name, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(csrf_check)])
    app.add_middleware(SessionMiddleware, secret_key=secret, session_cookie="srplus", same_site="lax",
                       https_only=settings.cookie_secure, max_age=max(1, settings.session_days) * 86400)
    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
    app.include_router(routes_core.router)
    app.include_router(routes_raids.router)
    app.include_router(routes_insights.router)
    app.include_router(routes_admin.router)
    app.include_router(routes_types.router)
    app.include_router(routes_schedules.router)
    app.include_router(routes_discord.router)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", csp)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if settings.cookie_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if not request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")  # pages personnelles : jamais en cache partagé
        return response

    @app.get("/healthz", include_in_schema=False)
    def healthz():
        return PlainTextResponse("ok")

    @app.exception_handler(NeedLogin)
    async def need_login(request: Request, exc: NeedLogin):
        flash(request, t("Connectez-vous pour accéder à cette page."), "warn")
        return back("/")

    @app.exception_handler(DataError)
    @app.exception_handler(OverflowError)
    async def bad_value(request: Request, exc: Exception):
        # Identifiant hors des bornes de la base (entier démesuré dans une adresse ou un formulaire).
        return render(request, "error.html", None, status_code=400, code=400, title=t("Valeur invalide"), detail="")

    @app.exception_handler(RequestValidationError)
    async def missing_field(request: Request, exc: RequestValidationError):
        # Champ vide ou mal formé : on revient au formulaire avec un message, jamais une page technique.
        if request.url.path.startswith("/discord/"):
            return PlainTextResponse(t("requête invalide"), status_code=400)
        flash(request, t("Un champ est vide ou invalide : vérifiez le formulaire."), "err")
        source = urlsplit(request.headers.get("referer", ""))
        same_site = source.netloc == request.url.netloc and source.path.startswith("/") and not source.path.startswith("//")
        return back(source.path + (f"?{source.query}" if source.query else "") if same_site else "/")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        messages = {403: t("Accès refusé"), 404: t("Page introuvable")}
        detail = exc.detail if isinstance(exc.detail, str) and exc.detail not in ("Not Found", "Forbidden") else ""
        return render(request, "error.html", None, status_code=exc.status_code, code=exc.status_code,
                      title=messages.get(exc.status_code, "Erreur"), detail=detail)

    return app


app = create_app()
