import os
from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.datastructures import FormData, Headers, MutableHeaders
from starlette.types import ASGIApp, Receive, Scope, Send

from .auth import csrf_token, current_user, login_required, verify_csrf
from .db import User, get_db
from .files import DOCUMENT_ACCEPT, DOCUMENT_FORMATS, FileError, FileStore, MAX_BATCH_SIZE, MAX_FILE_SIZE
from .values import display_decimal


APP_DIR = Path(__file__).resolve().parent
EXTRACTION_PREVIEW_PATH = "/tests/extraction"
templates = Jinja2Templates(directory=APP_DIR / "templates")
templates.env.filters["decimal_display"] = display_decimal
Database = Annotated[Session, Depends(get_db)]


def signed_in(request: Request, db: Database) -> User:
    return login_required(request, db)


ActiveUser = Annotated[User, Depends(signed_in)]


async def validated_form(request: Request):
    multipart = request.headers.get("content-type", "").startswith("multipart/form-data")
    max_fields = 26_200
    async with request.form(max_files=10, max_fields=24 if multipart else max_fields) as form:
        if len(form.multi_items()) > max_fields:
            raise HTTPException(413)
        verify_csrf(request, field(form, "csrf_token"))
        yield form


Form = Annotated[FormData, Depends(validated_form)]


def render(request: Request, name: str, user: User | None = None, status_code: int = 200, **context):
    common = dict(
        user=user,
        csrf_token=csrf_token(request),
        errors={},
        values={},
        notice=request.session.pop("notice", None),
        theme=request.cookies.get("controle_theme", "light"),
        document_accept=DOCUMENT_ACCEPT,
        document_formats=DOCUMENT_FORMATS,
    )
    return templates.TemplateResponse(
        request=request, name=f"{name}.html", context={**common, **context}, status_code=status_code,
    )


def field(form: FormData, key: str) -> str:
    value = form.get(key)
    return value if isinstance(value, str) else ""


def input_values(form: FormData, fields: tuple[str, ...]) -> dict[str, str]:
    return {key: field(form, key) for key in fields}


def redirect(path: str, request: Request | None = None, notice: str | None = None) -> RedirectResponse:
    if request is not None and notice:
        request.session["notice"] = notice
    return RedirectResponse(path, status_code=303)


def store_for(request: Request) -> FileStore:
    return request.app.state.store


def private_original(request: Request, path: str | None, name: str | None) -> FileResponse:
    if not path or not name:
        raise HTTPException(404, "Cet original est introuvable.")
    try:
        original = store_for(request).open_path(path)
        if not original.is_file():
            raise FileError
    except (FileError, OSError) as error:
        raise HTTPException(404, "Cet original est introuvable.") from error
    return FileResponse(original, filename=name, media_type="application/octet-stream")


def storage_root() -> str:
    return os.getenv("STORAGE_ROOT", "/app/storage/app/private")


def error_page(request: Request, exc: HTTPException, db: Session):
    if exc.status_code == 303 and exc.headers:
        return RedirectResponse(exc.headers["Location"], status_code=303)
    user = current_user(request, db)
    message = {
        400: "Le formulaire contient des données invalides.",
        403: "Vous n’avez pas l’autorisation d’effectuer cette action.",
        404: "La page ou le document demandé est introuvable.",
        405: "Cette action ne peut pas être effectuée de cette manière.",
        413: "La taille du formulaire dépasse la limite autorisée.",
        422: "Le formulaire contient des données invalides.",
    }.get(exc.status_code, "Une erreur empêche de terminer la demande.")
    if isinstance(exc.detail, str) and exc.status_code in (403, 404):
        message = exc.detail
    return render(request, "error", user, status_code=exc.status_code, status=exc.status_code, message=message)


class WebLimits:
    """Limit incoming multipart streams and prevent storage of private replies by browsers."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if not scope["path"].startswith("/static/"):
                    headers["Cache-Control"] = "private, no-store"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "same-origin"
            await send(message)

        headers = Headers(scope=scope)
        multipart = headers.get("content-type", "").lower().startswith("multipart/form-data")
        if multipart:
            upload_limit = MAX_FILE_SIZE if scope["path"].rstrip("/") == EXTRACTION_PREVIEW_PATH else MAX_BATCH_SIZE
            limit = upload_limit + 1024 * 1024
        else:
            limit = 8 * 1024 * 1024
        content_length = headers.get("content-length", "0")
        if content_length.isdecimal() and (len(content_length) > 10 or int(content_length) > limit):
            response = render(
                Request(scope), "error", status_code=413, status=413,
                message="La taille du formulaire dépasse la limite autorisée.",
            )
            await response(scope, receive, send_headers)
            return

        bytes_read = 0

        async def read_limited():
            nonlocal bytes_read
            message = await receive()
            if message["type"] == "http.request":
                bytes_read += len(message.get("body", b""))
                if bytes_read > limit:
                    raise HTTPException(413)
            return message

        await self.app(scope, read_limited, send_headers)
