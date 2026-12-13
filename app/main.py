"""Application factory, middleware and error pages."""

import logging
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .access import ShopClosed
from .routes import account, auth, dash, kiosk, operator, pay, public
from .security import sessions
from .security.sessions import CsrfError
from .settings import get_settings
from .templating import TEMPLATES_DIR, templates

log = logging.getLogger("signedqr")

CSP = (
    "default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; connect-src 'self'; font-src 'self'"
)


def database_down(exc: BaseException) -> bool:
    """True when the failure came from the database driver, not from the code."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, DBAPIError):
            return True
        current = current.__cause__ or current.__context__
    return False


def create_app() -> FastAPI:
    settings = get_settings()
    settings.validate_for_env()

    app = FastAPI(title="Signum", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=str(TEMPLATES_DIR.parent / "static")), name="static")

    app.include_router(public.router)
    app.include_router(auth.router)
    app.include_router(account.router)
    app.include_router(pay.router)
    app.include_router(kiosk.router)
    app.include_router(dash.router)
    app.include_router(operator.router)
    app.include_router(operator.legacy)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        response: Response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        response.headers["X-Request-ID"] = request_id
        if settings.is_prod:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    @app.exception_handler(CsrfError)
    async def csrf_handler(request: Request, exc: CsrfError):
        return templates.TemplateResponse(
            request, "errors/400.html",
            {"message": "That form has expired. Reload the page and try again."},
            status_code=400,
        )

    @app.exception_handler(ShopClosed)
    async def shop_closed(request: Request, exc: ShopClosed):
        data = sessions.load(request, settings.session_secret)
        response = templates.TemplateResponse(
            request, "errors/closed.html",
            {
                "settings": settings, "organisation": exc.organisation,
                "is_owner": exc.role == "owner", "csrf": data.csrf if data else "",
            },
            status_code=503,
        )
        # Staff lose the cookie; the owner keeps it, because the same page is
        # where the shop is reopened.
        if exc.role != "owner":
            sessions.clear(response)
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_handler(request: Request, exc: StarletteHTTPException):
        settings = get_settings()
        if exc.status_code == 404:
            return templates.TemplateResponse(
                request, "errors/404.html", {"settings": settings}, status_code=404
            )
        if exc.status_code == 403:
            return templates.TemplateResponse(
                request, "errors/403.html", {"settings": settings}, status_code=403
            )
        if exc.status_code == 401:
            target = "/signin?next=" + request.url.path
            return RedirectResponse(target, status_code=303)
        return templates.TemplateResponse(
            request, "errors/400.html", {"message": "The request could not be completed."},
            status_code=exc.status_code,
        )

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("unhandled error request_id=%s", getattr(request.state, "request_id", "?"))
        return templates.TemplateResponse(
            request, "errors/500.html",
            {
                "request_id": getattr(request.state, "request_id", "?"),
                "db_down": database_down(exc),
            },
            status_code=500,
        )

    @app.get("/healthz", response_class=HTMLResponse, include_in_schema=False)
    async def healthz():
        return HTMLResponse("ok")

    return app


app = create_app()
