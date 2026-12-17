from typing import Annotated

from fastapi import APIRouter, File, Query, UploadFile

from ..services.glm_ocr import GlmOcr, GlmOcrError
from ..services.pdf_extraction import normalize_image
from ..services.remote_ocr import OCR_IMAGE_PATH, OCR_TIMEOUT_LIMIT
from ..utils.uploads import read_upload


router = APIRouter()


@router.post(OCR_IMAGE_PATH, include_in_schema=False)
def transcribe_image(
    file: Annotated[UploadFile, File()],
    timeout: Annotated[float, Query(gt=0, le=OCR_TIMEOUT_LIMIT)],
    table: bool = False,
) -> list[list[str]]:
    content, extension = read_upload(file, {".png"})
    image = normalize_image(content, extension)
    model = GlmOcr.connect()
    if model is None:
        raise GlmOcrError("Le moteur GLM-OCR est indisponible.", 503)
    return model.read(image, table=table, timeout=timeout, required=True)
