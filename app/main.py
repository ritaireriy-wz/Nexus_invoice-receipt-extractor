"""The web app. Start it with:  uvicorn app.main:app"""

import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.sessions import SessionMiddleware

from app import worker
from app.admin import router as admin
from app.api import router as api
from app.config import get_settings
from app.db import get_engine
from app.demo import router as demo
from app.mailer import router as mailer
from app.web.pages import error_page
from app.web.pages import router as pages

WEB = Path(__file__).parent / "web"
STATIC = WEB / "static"
CONTENT_POLICY = (
    "default-src 'self'; img-src 'self' blob: data:; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    get_engine()
    stop = threading.Event()
    thread = None
    if get_settings().run_worker:
        thread = threading.Thread(target=worker.run, args=(stop,), daemon=True)
        thread.start()
    yield
    stop.set()
    worker.wake.set()
    if thread:
        thread.join(timeout=10)


def create_app() -> FastAPI:
    settings = get_settings()
    if settings.hosted and not settings.database_url:
        return _without_database()
    app = FastAPI(
        title="Nexus HK",
        version="0.1.0",
        description="Upload, status, corrections, approval and export. Sign in first with "
        "POST /api/sign-in; the cookie it sets is needed for everything else.",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS") and _from_another_site(request):
            return JSONResponse({"detail": "Request refused."}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        # FastAPI's own API documentation page loads its viewer from another site.
        if request.url.path != "/docs":
            response.headers["Content-Security-Policy"] = CONTENT_POLICY
        if request.url.path.startswith("/static"):
            # A host's content network may keep these until the next deployment.
            response.headers["Cache-Control"] = "public, max-age=300, s-maxage=86400"
        else:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_key(),
        session_cookie="extractor",
        max_age=7 * 24 * 3600,
        same_site="lax",
        https_only=settings.secure_cookies,
    )

    @app.exception_handler(HTTPException)
    async def show_error(request: Request, error: HTTPException):
        if request.url.path.startswith("/api"):
            return JSONResponse({"detail": error.detail}, status_code=error.status_code)
        if error.status_code == 401:
            return RedirectResponse("/sign-in", status_code=303)
        message = (
            "There is no page at this address." if error.detail == "Not Found" else error.detail
        )
        return error_page(request, error.status_code, str(message))

    app.include_router(api)
    app.include_router(mailer)
    app.include_router(demo)
    app.include_router(admin)
    app.include_router(pages)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def _without_database() -> FastAPI:
    """A hosted copy can't keep anything until a database is connected, so it says how to."""
    app = FastAPI(openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.api_route("/{path:path}", methods=["GET", "POST"])
    def connect_database(path: str):
        return FileResponse(WEB / "templates" / "connect_database.html", status_code=503)

    return app


def _from_another_site(request: Request) -> bool:
    """Browsers say where a request came from. Tools such as curl don't, and carry no cookie."""
    origin = request.headers.get("origin")
    if origin:
        return urlparse(origin).netloc != request.headers.get("host")
    return request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none")


app = create_app()
