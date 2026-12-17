from typing import Annotated

from fastapi import APIRouter, Body, HTTPException

from ..services.checks import check
from ..schemas.controls import CHECK_EXAMPLES, CheckRequest, CheckResult
from ..schemas.errors import InvalidInput


router = APIRouter(tags=["Contrôles"])


@router.post("/check", response_model=CheckResult, responses={
    422: {"model": InvalidInput, "description": "Corps JSON, lignes ou données de référence invalides"},
})
def check_document(request: Annotated[CheckRequest, Body(openapi_examples=CHECK_EXAMPLES)]) -> CheckResult:
    """Contrôler les lignes du décompte et du bordereau extraites au préalable.

    Placez les `lines` de `POST /extract` dans `lines` et celles de
    `POST /extract-board` dans `contract`. Vous pouvez aussi transmettre les `totals`
    du décompte. L’exemple fourni permet de tester le contrôle directement.
    """
    try:
        return check(request)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
