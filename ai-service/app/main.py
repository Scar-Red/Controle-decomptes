import os
from collections.abc import Collection
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from .billing_extraction import extract_invoice
from .checks import check
from .extraction import DocumentReadError, extract_board, extract_xlsx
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
PDF_EXTENSIONS = frozenset({".pdf"})
DOCUMENT_EXTENSIONS = PDF_EXTENSIONS.union(IMAGE_FORMATS)
UPLOAD_ERRORS = {
    413: {"description": "Fichier supérieur à 20 Mio"},
    415: {"description": "Format autre que PDF, JPG, JPEG ou PNG"},
    422: {"description": "Document vide, endommagé ou hors limites"},
}
PDF_UPLOAD_ERRORS = {**UPLOAD_ERRORS, 415: {"description": "Fichier PDF exigé"}}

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


LegacyUpload = Annotated[bool, Query(include_in_schema=False)]


def read_upload(file: UploadFile, extensions: Collection[str] = DOCUMENT_EXTENSIONS) -> tuple[bytes, str]:
    extension = Path(file.filename or "").suffix.lower()
    if extension not in extensions:
        formats = ", ".join(item[1:].upper() for item in sorted(extensions))
        raise HTTPException(status_code=415, detail=f"Formats autorisés : {formats}.")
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


def read_accounting_upload(file: UploadFile, legacy_xlsx: bool, legacy_image: bool) -> tuple[bytes, str]:
    extensions = DOCUMENT_EXTENSIONS if legacy_image else PDF_EXTENSIONS
    return read_upload(file, extensions | {".xlsx"} if legacy_xlsx else extensions)


@app.post("/extract-document", response_model=DocumentOcrResult, responses={
    **UPLOAD_ERRORS,
    415: {"description": "Format incompatible avec le profil d’extraction"},
    502: {"description": "Réponse GLM-OCR invalide"},
    503: {"description": "Modèle GLM-OCR indisponible"},
    504: {"description": "Délai GLM-OCR dépassé"},
})
def read_with_glm(
    file: Annotated[UploadFile, File()], profile: ExtractionProfile = "texte", allow_fallback: bool = False,
) -> DocumentOcrResult:
    content, extension = read_upload(file, DOCUMENT_EXTENSIONS if profile == "texte" else PDF_EXTENSIONS)
    if profile == "facture" and allow_fallback:
        return DocumentOcrResult(engine="Lecture locale", profile=profile, result=extract_invoice(content, extension))
    if profile == "decompte" and allow_fallback:
        return DocumentOcrResult(
            engine="Lecture locale", profile=profile, result=extract_statement(content, extension, preview_seconds=GLM_PREVIEW_SECONDS),
        )
    fallback = allow_fallback and extension in IMAGE_FORMATS
    seconds = GLM_PREVIEW_SECONDS
    if fallback:
        seconds = GLM_IMAGE_SECONDS if os.getenv("GLM_OCR_DEVICE") == "cuda" else GLM_IMAGE_PREVIEW_WITH_FALLBACK_SECONDS
    try:
        if profile == "decompte":
            result = extract_statement(content, extension, force_glm=True, preview_seconds=seconds)
        elif profile == "facture":
            result = extract_invoice(content, extension, force_glm=True, preview_seconds=seconds)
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


@app.post("/extract", response_model=ExtractionResult, responses=PDF_UPLOAD_ERRORS)
def extract(
    file: Annotated[UploadFile, File()], legacy_xlsx: LegacyUpload = False, legacy_image: LegacyUpload = False,
) -> ExtractionResult:
    content, extension = read_accounting_upload(file, legacy_xlsx, legacy_image)
    if extension == ".xlsx":
        return extract_xlsx(content)
    return extract_statement(content, extension, preview_seconds=GLM_PREVIEW_SECONDS)


@app.post("/extract-invoice", response_model=InvoiceExtraction, responses=PDF_UPLOAD_ERRORS)
def read_invoice(
    file: Annotated[UploadFile, File()], legacy_xlsx: LegacyUpload = False, legacy_image: LegacyUpload = False,
) -> InvoiceExtraction:
    content, extension = read_accounting_upload(file, legacy_xlsx, legacy_image)
    return extract_invoice(content, extension)


@app.post("/extract-board", response_model=BoardExtraction, responses={
    **UPLOAD_ERRORS, 415: {"description": "Bordereau au format XLSX exigé"},
})
def read_board(file: Annotated[UploadFile, File()]) -> BoardExtraction:
    content, _ = read_upload(file, {".xlsx"})
    return extract_board(content)


@app.post("/check", response_model=CheckResult, responses={
    422: {"description": "Lignes ou données de référence invalides"},
})
def check_document(request: CheckRequest) -> CheckResult:
    try:
        return check(request)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
