from fastapi import APIRouter, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse

from ..services.auth import csrf_token
from ..utils.http import ActiveUser


router = APIRouter(tags=["Documentation"])


@router.get("/docs", include_in_schema=False, response_class=HTMLResponse)
def swagger(request: Request, user: ActiveUser):
    return get_swagger_ui_html(openapi_url="/openapi.json", title=f"{request.app.title} · API")


@router.get("/openapi.json", include_in_schema=False)
def openapi_schema(request: Request, user: ActiveUser):
    return request.app.openapi()


@router.get("/api/csrf", summary="Jeton CSRF de la session connectée")
def session_csrf(request: Request, user: ActiveUser) -> dict[str, str]:
    return {"csrf_token": csrf_token(request)}
