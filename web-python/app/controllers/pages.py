from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import text

from ..services.auth import current_user
from ..views.rendering import render
from ..utils.http import Database, redirect


router = APIRouter(tags=["Navigation"])


@router.get("/up")
def health(db: Database):
    db.execute(text("SELECT 1"))
    return {"status": "ok"}

@router.get("/", response_class=HTMLResponse)
def home(request: Request, db: Database):
    if current_user(request, db):
        return redirect("/dashboard")
    return render(request, "home")
