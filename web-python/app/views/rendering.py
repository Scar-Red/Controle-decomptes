from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from ..services.auth import csrf_token, current_user
from ..utils.files import DOCUMENT_ACCEPT, DOCUMENT_FORMATS
from ..models import User
from ..utils.values import display_decimal


VIEWS_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=VIEWS_DIR / "templates")
templates.env.filters["decimal_display"] = display_decimal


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
