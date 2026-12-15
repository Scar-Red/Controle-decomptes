import os

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .controllers import accounts, documentation, extraction_preview, markets, pages, statements
from .db import SessionLocal
from .utils.files import FileStore
from .views.rendering import VIEWS_DIR, error_page
from .utils.http import WebLimits, storage_root


def create_app() -> FastAPI:
    app = FastAPI(title="Contrôle des décomptes", docs_url=None, redoc_url=None, openapi_url=None)
    secret = os.getenv("CONTROLE_APP_KEY") or os.getenv("APP_KEY")
    if not secret:
        raise RuntimeError("Définissez CONTROLE_APP_KEY avant de lancer le serveur.")
    app.state.secret = secret
    app.state.store = FileStore(storage_root())
    app.add_middleware(WebLimits)
    app.add_middleware(
        SessionMiddleware, secret_key=secret, session_cookie="controle_session",
        same_site="lax", https_only=os.getenv("CONTROLE_COOKIE_SECURE") == "1", max_age=7200,
    )
    app.mount("/static", StaticFiles(directory=VIEWS_DIR / "static"), name="static")
    app.include_router(pages.router)
    app.include_router(accounts.router)
    app.include_router(markets.router)
    app.include_router(statements.router)
    app.include_router(extraction_preview.router)
    if os.getenv("CONTROLE_API_DOCS") == "1":
        app.include_router(documentation.router)
    app.add_exception_handler(StarletteHTTPException, http_error)
    app.add_exception_handler(RequestValidationError, invalid_request)
    return app


async def http_error(request: Request, exc: StarletteHTTPException):
    def respond():
        with SessionLocal() as db:
            return error_page(request, exc, db)

    return await run_in_threadpool(respond)

async def invalid_request(request: Request, exc: RequestValidationError):
    return await http_error(request, StarletteHTTPException(422))
