from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..services.extraction import DocumentReadError
from ..services.glm_ocr import GlmOcrError


def register_document_errors(app: FastAPI) -> None:
    app.add_exception_handler(DocumentReadError, unreadable_document)
    app.add_exception_handler(RequestValidationError, invalid_request)
    app.add_exception_handler(GlmOcrError, ocr_error)


async def ocr_error(_request: Request, error: GlmOcrError) -> JSONResponse:
    return JSONResponse(status_code=error.status_code, content={"detail": str(error)})


async def unreadable_document(_request: Request, error: DocumentReadError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(error)})


async def invalid_request(_request: Request, error: RequestValidationError) -> JSONResponse:
    details = []
    for issue in error.errors():
        location, error_type = issue["loc"], issue["type"]
        message = issue["msg"]
        if location == ("body", "file"):
            message = "Joignez un fichier dans le champ « file » en multipart/form-data."
        elif location == ("query", "profile"):
            message = "Sélectionnez le profil « texte », « decompte », « facture » ou « synthese » dans l’URL."
        elif error_type == "json_invalid":
            message = "Le corps de la requête contient un JSON invalide."
        elif location == ("body",):
            message = "Envoyez un objet JSON avec les champs « lines » et « contract »."
        elif error_type == "missing":
            message = "Ce champ est obligatoire."
        elif error_type == "decimal_parsing":
            message = "Saisissez un nombre avec un point comme séparateur décimal."
        details.append({"loc": location, "type": error_type, "msg": message})
    return JSONResponse(status_code=422, content={"detail": details})
