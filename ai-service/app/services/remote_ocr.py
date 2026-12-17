from dataclasses import dataclass

import httpx
from pydantic import TypeAdapter, ValidationError

from .glm_ocr import GlmOcrError


OCR_IMAGE_PATH = "/internal/ocr-image"
OCR_TIMEOUT_LIMIT = 600
OCR_ROWS = TypeAdapter(list[list[str]])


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
                response.raise_for_status()
            return OCR_ROWS.validate_json(response.content)
        except httpx.TimeoutException as error:
            failure = GlmOcrError("GLM-OCR a dépassé le délai de réponse.", 504)
            cause = error
        except httpx.TransportError as error:
            failure = GlmOcrError("Le moteur GLM-OCR est indisponible.", 503)
            cause = error
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            messages = {
                503: "Le moteur GLM-OCR est indisponible.",
                504: "GLM-OCR a dépassé le délai de réponse.",
            }
            failure = GlmOcrError(messages.get(status, "Le moteur GLM-OCR n’a pas pu lire la page."), status if status in messages else 502)
            cause = error
        except ValidationError as error:
            failure = GlmOcrError("Réponse GLM-OCR invalide.", 502)
            cause = error
        if required:
            raise failure from cause
        return []
