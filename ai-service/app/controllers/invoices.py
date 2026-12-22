import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import PureWindowsPath
from typing import Annotated, Literal, TypeVar

import httpx
from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, ValidationError, WithJsonSchema

from ..schemas.documents import (
    ExtractionResult, InvoiceControlResult, InvoiceExtraction, InvoiceRecord,
    MixedExtraction, StatementControlResult, StatementDocument, StatementRecord, SynthesisExtraction, SynthesisRecord,
)
from ..services.billing_extraction import extract_invoice
from ..services.extraction import extract_xlsx
from ..services.pdf_extraction import GLM_PREVIEW_SECONDS, IMAGE_FORMATS, extract_statement
from ..services.synthesis_extraction import extract_synthesis
from ..services.remote_ocr import ocr_batch_size
from ..utils.uploads import PDF_EXTENSIONS, PDF_UPLOAD_ERRORS, LegacyUpload, PdfUpload, read_accounting_upload, read_upload


router = APIRouter(tags=["Factures et décomptes"])
INVOICE_PATH = "/extract-invoice"
INVOICE_CONTROL_PATH = "/internal/extract-invoice"
STATEMENT_CONTROL_PATH = "/internal/extract-statement"
SYNTHESIS_CONTROL_PATH = "/internal/extract-synthesis"
MAX_STATEMENTS = 5
MAX_BATCH_SIZE = 100 * 1024 * 1024
StrictOcr = Annotated[bool, Query(description="Utiliser exclusivement GLM-OCR.")]
DocumentType = Literal["facture", "decompte", "mixte", "synthese"]
StatementUpload = Annotated[UploadFile, WithJsonSchema({"type": "string", "format": "binary"})]
ExtractionOutput = list[InvoiceRecord] | list[StatementRecord] | list[SynthesisRecord] | MixedExtraction
Result = TypeVar("Result", bound=BaseModel)


def proxy_extraction(
    service_url: str, path: str, result: type[Result], content: bytes, extension: str, *, strict_ocr: bool, timeout: int,
) -> Result:
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=5), trust_env=False) as client:
            response = client.post(
                service_url.rstrip("/") + path,
                files={"file": (f"document{extension}", content)},
                params={
                    "strict_ocr": strict_ocr, "legacy_xlsx": extension == ".xlsx", "legacy_image": extension in IMAGE_FORMATS,
                },
            )
        response.raise_for_status()
        return result.model_validate_json(response.content)
    except httpx.TimeoutException as error:
        raise HTTPException(504, "Le service d’extraction a dépassé le délai de réponse.") from error
    except httpx.TransportError as error:
        raise HTTPException(503, "Le service d’extraction est indisponible.") from error
    except httpx.HTTPStatusError as error:
        try:
            detail = error.response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        raise HTTPException(error.response.status_code, detail or "Le service d’extraction a rejeté le document.") from error
    except ValidationError as error:
        raise HTTPException(502, "Le service d’extraction a renvoyé un résultat invalide.") from error


def invoice_result(content: bytes, extension: str, *, strict_ocr: bool = False) -> InvoiceExtraction:
    if service_url := os.getenv("INVOICE_SERVICE_URL"):
        return proxy_extraction(
            service_url, INVOICE_CONTROL_PATH, InvoiceExtraction, content, extension,
            strict_ocr=strict_ocr, timeout=GLM_PREVIEW_SECONDS + 25 if strict_ocr else 240,
        )
    return extract_invoice(content, extension, force_glm=strict_ocr,
                           preview_seconds=GLM_PREVIEW_SECONDS if strict_ocr else None)


def statement_result(content: bytes, extension: str, *, strict_ocr: bool = False) -> ExtractionResult:
    if service_url := os.getenv("INVOICE_SERVICE_URL"):
        return proxy_extraction(
            service_url, STATEMENT_CONTROL_PATH, ExtractionResult, content, extension,
            strict_ocr=strict_ocr, timeout=GLM_PREVIEW_SECONDS + 25,
        )
    if extension == ".xlsx":
        return extract_xlsx(content)
    return extract_statement(content, extension, force_glm=strict_ocr, preview_seconds=GLM_PREVIEW_SECONDS)


def synthesis_result(content: bytes, *, strict_ocr: bool = False) -> SynthesisExtraction:
    if service_url := os.getenv("INVOICE_SERVICE_URL"):
        return proxy_extraction(
            service_url, SYNTHESIS_CONTROL_PATH, SynthesisExtraction, content, ".pdf",
            strict_ocr=strict_ocr, timeout=GLM_PREVIEW_SECONDS + 25,
        )
    return SynthesisExtraction(records=extract_synthesis(content, strict_ocr=strict_ocr))


def extract_mixed(file: UploadFile, statements: list[UploadFile], *, strict_ocr: bool) -> MixedExtraction:
    if not 1 <= len(statements) <= MAX_STATEMENTS:
        raise HTTPException(422, "En mode mixte, joignez une facture dans « file » et un à cinq PDF dans « decomptes ».")
    if sum(upload.size or 0 for upload in (file, *statements)) > MAX_BATCH_SIZE:
        raise HTTPException(413, "Le lot de PDF dépasse la limite de 100 Mio.")
    invoice, extension = read_upload(file, PDF_EXTENSIONS)
    prepared = []
    for upload in statements:
        name = PureWindowsPath(upload.filename or "").name
        try:
            content, _ = read_upload(upload, PDF_EXTENSIONS)
        except HTTPException as error:
            raise HTTPException(error.status_code, f"Décompte « {name} » : {error.detail}") from error
        prepared.append((name, content))
    if len(invoice) + sum(len(content) for _, content in prepared) > MAX_BATCH_SIZE:
        raise HTTPException(413, "Le lot de PDF dépasse la limite de 100 Mio.")
    def statement_document(item: tuple[str, bytes]) -> StatementDocument:
        name, content = item
        return StatementDocument(fichier=name, lignes=statement_result(content, ".pdf", strict_ocr=strict_ocr).public_records())

    if ocr_batch_size() > 1:
        with ThreadPoolExecutor(max_workers=min(ocr_batch_size(), len(prepared) + 1)) as workers:
            invoice_task = workers.submit(invoice_result, invoice, extension, strict_ocr=strict_ocr)
            statements_tasks = list(workers.map(statement_document, prepared))
            return MixedExtraction(facture=invoice_task.result().public_records(), decomptes=statements_tasks)
    return MixedExtraction(
        facture=invoice_result(invoice, extension, strict_ocr=strict_ocr).public_records(),
        decomptes=[statement_document(item) for item in prepared],
    )


@router.post(INVOICE_PATH, response_model=ExtractionOutput, responses={
    **PDF_UPLOAD_ERRORS,
    413: {"description": "Un fichier dépasse 20 Mio ou le lot dépasse 100 Mio"},
    502: {"description": "Réponse OCR invalide"},
    503: {"description": "Moteur OCR indisponible"},
    504: {"description": "Délai OCR dépassé"},
})
def read_accounting_documents(
    file: PdfUpload,
    type_document: Annotated[DocumentType, Query(description="Facture, décompte, synthèse ou envoi groupé avec mixte.")] = "facture",
    decomptes: Annotated[list[StatementUpload] | None, File(description="Un à cinq décomptes PDF en mode mixte.")] = None,
    strict_ocr: StrictOcr = False,
    legacy_xlsx: LegacyUpload = False,
    legacy_image: LegacyUpload = False,
) -> ExtractionOutput:
    """Extraire une facture ou un décompte depuis le champ `file`.

    Pour un décompte, chaque prestation reconnue produit un objet JSON avec son
    code, les trois quantités, le prix unitaire HT et le montant HT. Les nombres
    ont deux décimales séparées par un point. Une valeur illisible ou absente
    est représentée par une chaîne vide.

    En mode `mixte`, envoyez la facture dans `file` et les décomptes
    dans des champs `decomptes`. Les résultats sont regroupés par fichier.
    """
    if type_document == "mixte":
        return extract_mixed(file, decomptes or [], strict_ocr=strict_ocr)
    if decomptes:
        raise HTTPException(422, "Le champ « decomptes » est réservé au mode mixte.")
    if type_document == "synthese":
        content, _ = read_upload(file, PDF_EXTENSIONS)
        return synthesis_result(content, strict_ocr=strict_ocr).records
    content, extension = read_accounting_upload(file, legacy_xlsx, legacy_image)
    if type_document == "decompte":
        return statement_result(content, extension, strict_ocr=strict_ocr).public_records()
    return invoice_result(content, extension, strict_ocr=strict_ocr).public_records()


@router.post(INVOICE_CONTROL_PATH, response_model=InvoiceControlResult, include_in_schema=False)
def read_invoice_for_control(
    file: PdfUpload,
    strict_ocr: StrictOcr = False,
    legacy_xlsx: LegacyUpload = False,
    legacy_image: LegacyUpload = False,
) -> InvoiceControlResult:
    content, extension = read_accounting_upload(file, legacy_xlsx, legacy_image)
    extraction = invoice_result(content, extension, strict_ocr=strict_ocr)
    return InvoiceControlResult.model_validate(extraction, from_attributes=True)


@router.post(STATEMENT_CONTROL_PATH, response_model=StatementControlResult, include_in_schema=False)
def read_statement_for_control(
    file: PdfUpload, strict_ocr: StrictOcr = False, legacy_xlsx: LegacyUpload = False, legacy_image: LegacyUpload = False,
) -> StatementControlResult:
    content, extension = read_accounting_upload(file, legacy_xlsx, legacy_image)
    extraction = statement_result(content, extension, strict_ocr=strict_ocr)
    return StatementControlResult.model_validate(extraction, from_attributes=True)


@router.post(SYNTHESIS_CONTROL_PATH, response_model=SynthesisExtraction, include_in_schema=False)
def read_synthesis_for_control(file: PdfUpload, strict_ocr: StrictOcr = False) -> SynthesisExtraction:
    content, _ = read_upload(file, PDF_EXTENSIONS)
    return synthesis_result(content, strict_ocr=strict_ocr)
