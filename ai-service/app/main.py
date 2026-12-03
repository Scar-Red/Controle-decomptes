import os
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from .billing_extraction import extract_board, extract_invoice
from .checks import check
from .extraction import DocumentReadError, extract_xlsx
from .glm_ocr import GlmOcrError
from .pdf_extraction import (
    GLM_IMAGE_PREVIEW_WITH_FALLBACK_SECONDS, GLM_IMAGE_SECONDS, GLM_PREVIEW_SECONDS, IMAGE_FORMATS,
    document_pages, extract_statement, image_fallback_text,
)
from .schemas import (
    BoardExtraction, CheckRequest, CheckResult, ExtractionResult, InvoiceExtraction,
    DocumentOcrResult, ExtractionProfile, TextExtraction, TextPage,
)


MAX_UPLOAD_SIZE = 20 * 1024 * 1024
UPLOAD_ERRORS = {
    413: {"description": "Fichier supérieur à 20 Mio"},
    415: {"description": "Format autre que PDF, JPG, JPEG ou PNG"},
    422: {"description": "Document vide, endommagé ou hors limites"},
}

app = FastAPI(
    title="Contrôle des décomptes",
    description="Extraction documentaire locale et moteur de contrôle contractuel.",
    version="1.0.0",
)


@app.exception_handler(DocumentReadError)
async def unreadable_document(_request: Request, error: DocumentReadError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(error)})


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


LegacyXlsx = Annotated[bool, Query(include_in_schema=False)]


def read_upload(file: UploadFile, *, legacy_xlsx: bool = False) -> tuple[bytes, str]:
    extension = Path(file.filename or "").suffix.lower()
    if not (extension == ".pdf" or extension in IMAGE_FORMATS or (legacy_xlsx and extension == ".xlsx")):
        raise HTTPException(status_code=415, detail="Les formats acceptés sont PDF, JPG, JPEG et PNG.")
    if file.size is not None and file.size > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=413, detail="Le document dépasse la limite de 20 Mio.")
    content = file.file.read(MAX_UPLOAD_SIZE + 1)
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=413, detail="Le document dépasse la limite de 20 Mio.")
    if not content:
        raise HTTPException(status_code=422, detail="Le document est vide.")
    if extension == ".pdf" and b"%PDF-" not in content[:1024]:
        raise HTTPException(status_code=422, detail="Le contenu du fichier ne correspond pas à un PDF.")
    return content, extension


@app.post("/extract-document", response_model=DocumentOcrResult, responses={
    **UPLOAD_ERRORS,
    502: {"description": "Réponse GLM-OCR invalide"},
    503: {"description": "Modèle GLM-OCR indisponible"},
    504: {"description": "Délai GLM-OCR dépassé"},
})
def read_with_glm(
    file: Annotated[UploadFile, File()], profile: ExtractionProfile = "texte", allow_fallback: bool = False,
) -> DocumentOcrResult:
    content, extension = read_upload(file)
    fallback = allow_fallback and extension in IMAGE_FORMATS
    seconds = GLM_PREVIEW_SECONDS
    if fallback:
        seconds = GLM_IMAGE_SECONDS if os.getenv("GLM_OCR_DEVICE") == "cuda" else GLM_IMAGE_PREVIEW_WITH_FALLBACK_SECONDS
    try:
        if profile == "decompte":
            result = extract_statement(content, extension, force_glm=True, preview_seconds=seconds)
        elif profile == "facture":
            result = extract_invoice(content, extension, force_glm=True, preview_seconds=seconds)
        elif profile == "bordereau":
            result = extract_board(content, extension, force_glm=True, preview_seconds=seconds)
        else:
            pages = [
                TextPage(page=number, text="\n".join(" ".join(row) for row in rows.cells or []).strip())
                for number, rows, _ in document_pages(
                    content, extension, bool, table=False, force_glm=True, preview_seconds=seconds,
                )
            ]
            result = TextExtraction(
                pages=pages,
                issues=[f"Page {page.page} : aucun texte reconnu." for page in pages if not page.text],
            )
    except GlmOcrError as error:
        if fallback and error.status_code in (502, 504) and (text := image_fallback_text(content, extension)):
            return DocumentOcrResult(
                engine="Tesseract", profile=profile,
                result=TextExtraction(
                    pages=[TextPage(page=1, text=text)],
                    issues=[f"{error} La transcription de secours fournit du texte à vérifier sur l’original."],
                ),
            )
        raise HTTPException(status_code=error.status_code, detail=str(error)) from error
    return DocumentOcrResult(profile=profile, result=result)


@app.post("/extract", response_model=ExtractionResult, responses=UPLOAD_ERRORS)
def extract(file: Annotated[UploadFile, File()], legacy_xlsx: LegacyXlsx = False) -> ExtractionResult:
    content, extension = read_upload(file, legacy_xlsx=legacy_xlsx)
    if extension == ".xlsx":
        return extract_xlsx(content)
    return extract_statement(content, extension)


@app.post("/extract-invoice", response_model=InvoiceExtraction, responses=UPLOAD_ERRORS)
def read_invoice(file: Annotated[UploadFile, File()], legacy_xlsx: LegacyXlsx = False) -> InvoiceExtraction:
    content, extension = read_upload(file, legacy_xlsx=legacy_xlsx)
    return extract_invoice(content, extension)


@app.post("/extract-board", response_model=BoardExtraction, response_model_exclude_defaults=True, responses=UPLOAD_ERRORS)
def read_board(file: Annotated[UploadFile, File()]) -> BoardExtraction:
    content, extension = read_upload(file)
    return extract_board(content, extension)


@app.post("/check", response_model=CheckResult, responses={
    422: {"description": "Lignes ou données de référence invalides"},
})
def check_document(request: CheckRequest) -> CheckResult:
    try:
        return check(request)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
