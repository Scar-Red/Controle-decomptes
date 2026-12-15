from fastapi import APIRouter, HTTPException

from ..services.checks import check
from ..schemas.controls import CheckRequest, CheckResult


router = APIRouter(tags=["Contrôles"])


@router.post("/check", response_model=CheckResult, responses={
    422: {"description": "Lignes ou données de référence invalides"},
})
def check_document(request: CheckRequest) -> CheckResult:
    try:
        return check(request)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
