from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, HTTPException, UploadFile

from .checks import check
from .extraction import DocumentReadError, extract_xlsx
from .pdf_extraction import extract_pdf
from .schemas import CheckRequest, CheckResult, ExtractionResult


MAX_UPLOAD_SIZE = 20 * 1024 * 1024

app = FastAPI(
    title="Contrôle des décomptes",
    description="Extraction documentaire locale et moteur de contrôle contractuel.",
    version="1.0.0",
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/extract", response_model=ExtractionResult, responses={
    413: {"description": "Fichier supérieur à 20 Mio"},
    415: {"description": "Format autre que PDF ou XLSX"},
    422: {"description": "Document vide, endommagé ou hors limites"},
})
def extract(file: Annotated[UploadFile, File()]) -> ExtractionResult:
    extension = Path(file.filename or "").suffix.lower()
    if extension not in (".pdf", ".xlsx"):
        raise HTTPException(status_code=415, detail="Les formats acceptés sont PDF et XLSX.")
    if file.size is not None and file.size > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=413, detail="Le document dépasse la limite de 20 Mio.")
    content = file.file.read(MAX_UPLOAD_SIZE + 1)
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=413, detail="Le document dépasse la limite de 20 Mio.")
    if not content:
        raise HTTPException(status_code=422, detail="Le document est vide.")
    try:
        return extract_xlsx(content) if extension == ".xlsx" else extract_pdf(content)
    except DocumentReadError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post("/check", response_model=CheckResult, responses={
    422: {"description": "Lignes ou données de référence invalides"},
})
def check_document(request: CheckRequest) -> CheckResult:
    try:
        return check(request)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
