"""Application factory, middleware and error pages."""

import logging
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .access import ShopClosed
from .routes import account, auth, dash, kiosk, operator, pay, public, staff
from .security import sessions
from .security.sessions import CsrfError
from .services import trusted_devices
from .settings import get_settings
from .templating import TEMPLATES_DIR, templates

log = logging.getLogger("signedqr")

CSP = (
    "default-src 'self'; img-src 'self' data:; script-src 'self'; style-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; connect-src 'self'; font-src 'self'"
)


def database_problem(exc: BaseException) -> str | None:
    """Classify a database failure: connection, schema or other DB error.

    A missing column or an unmigrated database is a schema problem, not
    an unreachable database. The error page must not claim the database
    is down when the real cause is a pending migration.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        text = str(current).lower()
        if "undefinedcolumn" in text or "undefinedtable" in text \
                or "does not exist" in text or "no such column" in text:
            return "schema"
        if isinstance(current, ProgrammingError):
            return "schema"
        if isinstance(current, (OperationalError, OSError, TimeoutError, ConnectionError)):
            return "connection"
        if isinstance(current, DBAPIError):
            return "database"
        current = current.__cause__ or current.__context__
    return None


def database_down(exc: BaseException) -> bool:
    """True only when the failure is a real database connection problem."""
    return database_problem(exc) == "connection"


def create_app() -> FastAPI:
    # Build the FastAPI app: routers, middleware and error pages.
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
    app.include_router(staff.router)
    app.include_router(operator.router)
    app.include_router(operator.legacy)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        # Add security headers, private caching and a request id to every response.
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        # A trusted staff-check device cookie may open the standalone
        # staff-check page only. On every other route (dashboard,
        # settings, CSV export, invitations, /ops, every mutation) a
        # request that carries it is refused, even before routing.
        path = request.url.path
        device_cookie = request.cookies.get(trusted_devices.COOKIE)
        if device_cookie and not (
            path == trusted_devices.COOKIE_PATH
            or path.startswith(trusted_devices.COOKIE_PATH + "/")
        ):
            response: Response = templates.TemplateResponse(
                request, "errors/403.html", {"settings": settings}, status_code=403
            )
        else:
            response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        response.headers["X-Request-ID"] = request_id
        # The console, operator console, auth/invite pages, kiosk API and
        # payment pages carry account, invitation or payment details
        # (amounts, plates, references): never let a browser or proxy
        # cache them, so Back after sign-out or after paying cannot
        # redisplay them. Public pages keep their own caching.
        private = (
            path in ("/app", "/pay", "/p", "/ops", "/operator",
                     "/signin", "/register", "/signout")
            or path.startswith((
                "/app/", "/pay/", "/p/", "/ops/", "/operator/",
                "/signin/", "/register/", "/invite/", "/kiosk/api",
            ))
            or path.startswith("/staff-check")
        )
        if private:
            response.headers["Cache-Control"] = "no-store"
        if settings.is_prod:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    @app.exception_handler(trusted_devices.DeviceRefused)
    async def device_refused(request: Request, exc: trusted_devices.DeviceRefused):
        # Answer 403 when a staff-check device cookie is not valid here.
        return templates.TemplateResponse(
            request, "errors/403.html", {"settings": settings}, status_code=403
        )

    @app.exception_handler(CsrfError)
    async def csrf_handler(request: Request, exc: CsrfError):
        # Answer 400 when a form token is missing or wrong.
        return templates.TemplateResponse(
            request, "errors/400.html",
            {"message": "That form has expired. Reload the page and try again."},
            status_code=400,
        )

    @app.exception_handler(ShopClosed)
    async def shop_closed(request: Request, exc: ShopClosed):
        # Show the closed-shop page; only the owner keeps a session.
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
        # Map HTTP errors to the HTML pages, or redirect 401 to sign-in.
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
        # Log the error and show the 500 page with a request id.
        log.exception("unhandled error request_id=%s", getattr(request.state, "request_id", "?"))
        return templates.TemplateResponse(
            request, "errors/500.html",
            {
                "request_id": getattr(request.state, "request_id", "?"),
                "db_down": database_down(exc),
                "db_problem": database_problem(exc),
            },
            status_code=500,
        )

    @app.get("/healthz", response_class=HTMLResponse, include_in_schema=False)
    async def healthz():
        # Simple health check for the host.
        return HTMLResponse("ok")

    return app


app = create_app()
