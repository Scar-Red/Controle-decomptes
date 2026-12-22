import asyncio
import os
from dataclasses import dataclass

import httpx
from pydantic import TypeAdapter, ValidationError

from .glm_ocr import GlmOcrError


OCR_IMAGE_PATH = "/internal/ocr-image"
OCR_TIMEOUT_LIMIT = 600
OCR_ROWS = TypeAdapter(list[list[str]])


def ocr_batch_size() -> int:
    return max(1, min(64, int(os.getenv("GLM_OCR_BATCH_SIZE", "1"))))


def response_rows(response: httpx.Response) -> list[list[str]]:
    response.raise_for_status()
    return OCR_ROWS.validate_json(response.content)


def remote_failure(error: Exception) -> GlmOcrError:
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        return GlmOcrError("GLM-OCR a dépassé le délai de réponse.", 504)
    if isinstance(error, httpx.TransportError):
        return GlmOcrError("Le moteur GLM-OCR est indisponible.", 503)
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        messages = {
            503: "Le moteur GLM-OCR est indisponible.",
            504: "GLM-OCR a dépassé le délai de réponse.",
        }
        return GlmOcrError(messages.get(status, "Le moteur GLM-OCR n’a pas pu lire la page."),
                           status if status in messages else 502)
    return GlmOcrError("Réponse GLM-OCR invalide.", 502)


@dataclass(frozen=True)
class RemoteGlmOcr:
    base_url: str

    def read(self, image: bytes, *, table: bool, timeout: float, required: bool = False) -> list[list[str]]:
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=min(5, timeout)), trust_env=False) as client:
                response = client.post(
                    self.base_url.rstrip("/") + OCR_IMAGE_PATH,
                    params={"table": table, "timeout": min(timeout, OCR_TIMEOUT_LIMIT)},
                    files={"file": ("page.png", image, "image/png")},
                )
            return response_rows(response)
        except (httpx.HTTPError, ValidationError) as error:
            if required:
                raise remote_failure(error) from error
        return []

    async def _batch(self, images: list[bytes], table: bool, timeout: float) -> list:
        limit = asyncio.Semaphore(ocr_batch_size())
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=min(5, timeout)), trust_env=False) as client:
            async def submit(image: bytes):
                async with limit:
                    response = await client.post(
                        self.base_url.rstrip("/") + OCR_IMAGE_PATH,
                        params={"table": table, "timeout": min(timeout, OCR_TIMEOUT_LIMIT)},
                        files={"file": ("page.png", image, "image/png")},
                    )
                    return response_rows(response)

            async with asyncio.timeout(timeout):
                return await asyncio.gather(*(submit(image) for image in images), return_exceptions=True)

    def read_many(self, images: list[bytes], *, table: bool, timeout: float, required: bool = False) -> list[list[list[str]]]:
        try:
            responses = asyncio.run(self._batch(images, table, timeout))
        except TimeoutError as error:
            if required:
                raise remote_failure(error) from error
            return [[] for _ in images]
        rows = []
        for response in responses:
            if isinstance(response, Exception):
                if required:
                    raise remote_failure(response) from response
                rows.append([])
            else:
                rows.append(response)
        return rows
