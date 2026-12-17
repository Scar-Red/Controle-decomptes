from collections.abc import Collection
from pathlib import Path
from typing import Annotated

from fastapi import File, HTTPException, Query, UploadFile

from ..schemas.errors import InvalidInput
from ..services.pdf_extraction import IMAGE_FORMATS


MAX_UPLOAD_SIZE = 20 * 1024 * 1024
PDF_EXTENSIONS = frozenset({".pdf"})
DOCUMENT_EXTENSIONS = PDF_EXTENSIONS.union(IMAGE_FORMATS)
UPLOAD_ERRORS = {
    413: {"description": "Fichier supérieur à 20 Mio"},
    415: {"description": "Format autre que PDF, JPG, JPEG ou PNG"},
    422: {"model": InvalidInput, "description": "Fichier manquant, illisible ou paramètres invalides"},
}
PDF_UPLOAD_ERRORS = {**UPLOAD_ERRORS, 415: {"description": "Fichier PDF exigé"}}
PdfUpload = Annotated[UploadFile, File(
    description="Document PDF, 20 Mio maximum.", json_schema_extra={"format": "binary"},
)]
LegacyUpload = Annotated[bool, Query(include_in_schema=False)]


def read_upload(file: UploadFile, extensions: Collection[str]) -> tuple[bytes, str]:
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
