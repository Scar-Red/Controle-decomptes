import os
from typing import Annotated

from fastapi import APIRouter, File, HTTPException, Query, UploadFile

from .invoices import invoice_result, statement_result, synthesis_result
from ..services.extraction import extract_board
from ..services.glm_ocr import GlmOcrError
from ..services.pdf_extraction import (
    GLM_IMAGE_PREVIEW_WITH_FALLBACK_SECONDS, GLM_IMAGE_SECONDS, GLM_PREVIEW_SECONDS, IMAGE_FORMATS,
    document_pages, image_fallback_text,
)
from ..schemas.documents import (
    BoardExtraction, DocumentOcrResult, ExtractionProfile, InvoiceRecord, StatementRecord, SynthesisRecord, TextExtraction, TextPage,
)
from ..utils.uploads import DOCUMENT_EXTENSIONS, PDF_EXTENSIONS, UPLOAD_ERRORS, read_upload


router = APIRouter(tags=["Extraction"])


# Keep the binary format for multipart clients that use it to render a file picker.
DocumentUpload = Annotated[UploadFile, File(
    description="PDF. Le profil texte accepte également JPG, JPEG et PNG. 20 Mio maximum.",
    json_schema_extra={"format": "binary"},
)]
BoardUpload = Annotated[UploadFile, File(
    description="Bordereau de prix au format XLSX, 20 Mio maximum.", json_schema_extra={"format": "binary"},
)]


@router.post("/extract-document", response_model=DocumentOcrResult | list[InvoiceRecord] | list[StatementRecord] | list[SynthesisRecord], responses={
    **UPLOAD_ERRORS,
    415: {"description": "Format incompatible avec le profil d’extraction"},
    502: {"description": "Réponse GLM-OCR invalide"},
    503: {"description": "Modèle GLM-OCR indisponible"},
    504: {"description": "Délai GLM-OCR dépassé"},
})
def read_with_glm(
    file: DocumentUpload,
    profile: Annotated[ExtractionProfile, Query(description="Type de document à lire.")] = "texte",
    allow_fallback: Annotated[bool, Query(description="Autoriser la lecture de secours.")] = False,
) -> DocumentOcrResult | list[InvoiceRecord] | list[StatementRecord] | list[SynthesisRecord]:
    content, extension = read_upload(file, DOCUMENT_EXTENSIONS if profile == "texte" else PDF_EXTENSIONS)
    if profile == "facture":
        return invoice_result(content, extension, strict_ocr=not allow_fallback).public_records()
    if profile == "decompte":
        return statement_result(content, extension, strict_ocr=not allow_fallback).public_records()
    if profile == "synthese":
        return synthesis_result(content, strict_ocr=not allow_fallback).records
    fallback = allow_fallback and extension in IMAGE_FORMATS
    seconds = GLM_PREVIEW_SECONDS
    if fallback:
        seconds = GLM_IMAGE_SECONDS if os.getenv("GLM_OCR_DEVICE") == "cuda" else GLM_IMAGE_PREVIEW_WITH_FALLBACK_SECONDS
    try:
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


@router.post("/extract-board", response_model=BoardExtraction, responses={
    **UPLOAD_ERRORS, 415: {"description": "Bordereau au format XLSX exigé"},
})
def read_board(file: BoardUpload) -> BoardExtraction:
    content, _ = read_upload(file, {".xlsx"})
    return extract_board(content)
