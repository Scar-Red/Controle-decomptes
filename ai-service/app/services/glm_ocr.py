import base64
import logging
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from threading import Lock
from time import monotonic

import httpx
from PIL import Image

from ..db.model_store import MODEL_ID, model_directory
from .extraction import ALIASES, MAX_COLUMNS, label, parse_decimal


MAX_NEW_TOKENS = 4096
MAX_TEXT_CHARS = 40000
INFERENCE_LOCK = Lock()
LOGGER = logging.getLogger(__name__)
# Recognize known OCR variants of headers while preserving all transcribed values.
GLM_HEADER_ALIASES = ALIASES | {
    "ddesignation": "designation",
    "dsignation": "designation",
    "unit": "unit",
    "quantit": "quantity",
    "quantitprcdente": "previous_quantity",
    "quantitprcidente": "previous_quantity",
    "quantitdumois": "month_quantity",
    "quantitcumul": "cumulative_quantity",
    "quantitcumule": "cumulative_quantity",
}


class GlmOcrError(RuntimeError):
    def __init__(self, message: str, status_code: int):
        super().__init__(message)
        self.status_code = status_code


def transcribe_mtp(image: bytes, prompt: str, timeout: float) -> str:
    """Keep the request on the Compose network. Only the server allocates GPU memory."""
    data = base64.b64encode(image).decode("ascii")
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=min(5, timeout)), trust_env=False) as client:
            response = client.post("http://ocr-mtp:8080/v1/chat/completions", json={
                "model": MODEL_ID,
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + data}},
                    {"type": "text", "text": prompt},
                ]}],
                "temperature": 0, "max_tokens": MAX_NEW_TOKENS,
            })
        response.raise_for_status()
        choice = response.json()["choices"][0]
        if choice["finish_reason"] != "stop":
            raise GlmOcrError("Le serveur GLM-OCR a renvoyé une transcription incomplète.", 502)
        text = choice["message"]["content"]
        if not isinstance(text, str):
            raise ValueError("Invalid content")
        return text
    except httpx.TimeoutException as error:
        raise GlmOcrError("GLM-OCR a dépassé le délai de réponse.", 504) from error
    except httpx.TransportError as error:
        raise GlmOcrError("Le serveur GLM-OCR MTP est indisponible.", 503) from error
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        raise GlmOcrError("Échec du traitement GLM-OCR MTP.", status if status in (503, 504) else 502) from error
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise GlmOcrError("Réponse GLM-OCR MTP invalide.", 502) from error


@lru_cache(maxsize=1)
def load_transformers(model_dir: Path, preference: str):
    import torch
    from transformers import AutoProcessor, GlmOcrForConditionalGeneration

    device = "cuda" if preference == "auto" and torch.cuda.is_available() else preference
    if device == "auto":
        device = "cpu"
    if device == "cuda" and not torch.cuda.is_available():
        raise GlmOcrError("GLM-OCR Hugging Face ne détecte pas de GPU CUDA disponible.", 503)

    dtype = torch.bfloat16 if device == "cuda" and torch.cuda.is_bf16_supported() else torch.float32
    processor = AutoProcessor.from_pretrained(model_dir, local_files_only=True, trust_remote_code=False)
    model = GlmOcrForConditionalGeneration.from_pretrained(
        model_dir, local_files_only=True, use_safetensors=True, dtype=dtype,
    ).to(device).eval()
    return processor, model, torch.inference_mode


@dataclass(frozen=True)
class GlmOcr:
    model_dir: Path
    device: str
    use_mtp: bool = False

    @classmethod
    def connect(cls) -> "GlmOcr | None":
        directory = model_directory()
        if os.getenv("GLM_OCR_BACKEND") == "mtp":
            return cls(directory, "cuda", use_mtp=True)
        if not ((directory / "config.json").is_file() and (directory / "model.safetensors").is_file()):
            return None
        return cls(directory, os.environ.get("GLM_OCR_DEVICE", "auto"))

    def read(self, image: bytes, *, table: bool, timeout: float, required: bool = False) -> list[list[str]]:
        try:
            prompt = "Table Recognition:" if table else "Text Recognition:"
            return output_rows(self.transcribe(image, prompt, timeout), table=table)
        except GlmOcrError:
            if required:
                raise
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            LOGGER.warning("GLM-OCR Hugging Face: échec de l’inférence locale (%s).", type(error).__name__)
            if required:
                raise GlmOcrError("GLM-OCR Hugging Face n’a pas pu exécuter l’inférence locale.", 502) from error
        return []

    def transcribe(self, image: bytes, prompt: str, timeout: float) -> str:
        deadline = monotonic() + timeout
        deadline_error = "GLM-OCR a dépassé le délai de réponse."
        if self.use_mtp and timeout > 0:
            return transcribe_mtp(image, prompt, timeout)
        if timeout <= 0 or not INFERENCE_LOCK.acquire(timeout=timeout):
            raise GlmOcrError(deadline_error, 504)
        try:
            processor, model, inference_mode = load_transformers(self.model_dir, self.device)
            with Image.open(BytesIO(image)) as source, source.convert("RGB") as page:
                messages = [{"role": "user", "content": [
                    {"type": "image", "image": page},
                    {"type": "text", "text": prompt},
                ]}]
                inputs = processor.apply_chat_template(
                    messages, tokenize=True, add_generation_prompt=True,
                    return_dict=True, return_tensors="pt",
                ).to(device=model.device, dtype=model.dtype)
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise GlmOcrError(deadline_error, 504)
                with inference_mode():
                    output = model.generate(
                        **inputs, do_sample=False, max_new_tokens=MAX_NEW_TOKENS, max_time=remaining,
                    )
            generated = output[0, inputs["input_ids"].shape[-1]:]
            if monotonic() >= deadline:
                LOGGER.warning("Délai GLM-OCR dépassé après %d jetons générés.", len(generated))
                raise GlmOcrError(deadline_error, 504)
            if len(generated) >= MAX_NEW_TOKENS:
                raise GlmOcrError("GLM-OCR a renvoyé une transcription incomplète.", 502)
            return processor.decode(generated, skip_special_tokens=True)
        finally:
            INFERENCE_LOCK.release()


class HtmlTables(HTMLParser):
    def __init__(self, *, preserve_text: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[str]]] = []
        self.preserve_text = preserve_text
        self.ordered_rows: list[list[str]] = []
        self.text_fragments: list[str] = []
        self.table: list[list[str]] | None = None
        self.row: dict[int, str] | None = None
        self.cell: list[str] | None = None
        self.occupied: dict[int, int] = {}
        self.colspan = 1
        self.rowspan = 1
        self.valid = True

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.flush_text()
            self.table, self.occupied, self.valid = [], {}, True
        elif tag == "tr" and self.table is not None:
            self.row = dict.fromkeys(self.occupied, "")
            self.occupied = {col: rows - 1 for col, rows in self.occupied.items() if rows > 1}
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
            attributes = dict(attrs)
            self.colspan = self.span(attributes.get("colspan", "1"))
            self.rowspan = self.span(attributes.get("rowspan", "1"))
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")
        elif tag == "br" and self.preserve_text and self.table is None:
            self.text_fragments.append("\n")

    def flush_text(self):
        for line in "".join(self.text_fragments).splitlines():
            line = " ".join(line.split()).replace("**", "").lstrip("# ")
            if line and not line.startswith("```"):
                self.ordered_rows.append([line])
        self.text_fragments.clear()

    def span(self, value) -> int:
        if value is None or not re.fullmatch(r"[1-9][0-9]{0,2}", value) or int(value) > MAX_COLUMNS:
            self.valid = False
            return 1
        return int(value)

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)
        elif self.preserve_text and self.table is None:
            self.text_fragments.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None and self.row is not None:
            start = next((col for col in range(MAX_COLUMNS) if col not in self.row), MAX_COLUMNS)
            end = start + self.colspan
            if end > MAX_COLUMNS or any(col in self.row for col in range(start, end)):
                self.valid = False
            else:
                self.row.update(dict.fromkeys(range(start, end), ""))
                self.row[start] = " ".join("".join(self.cell).split())
                if self.rowspan > 1:
                    self.occupied.update(dict.fromkeys(range(start, end), self.rowspan - 1))
            self.cell = None
        elif tag == "tr" and self.table is not None and self.row is not None:
            if self.row:
                self.table.append([self.row.get(col, "") for col in range(max(self.row) + 1)])
            self.row = None
        elif tag == "table" and self.table is not None:
            if self.valid and self.table:
                self.tables.append(self.table)
                if self.preserve_text:
                    self.ordered_rows.extend(self.table)
            self.table, self.row, self.cell = None, None, None
        elif self.preserve_text and self.table is None and tag in {"p", "div", "h1", "h2", "li"}:
            self.text_fragments.append("\n")


def output_rows(content: str, *, table: bool) -> list[list[str]]:
    if len(content) > MAX_TEXT_CHARS:
        return []
    parser = HtmlTables(preserve_text=not table)
    if re.search(r"<table[\s>]", content, flags=re.IGNORECASE):
        parser.feed(content)
        parser.close()
        if not table:
            parser.flush_text()
            return parser.ordered_rows
        rows: list[list[str]] = []
        for block in parser.tables:
            if rows:
                rows.append([])
            rows.extend(block)
        return rows

    rows = []
    for line in content.splitlines():
        line = line.strip().replace("**", "")
        if not line or line.startswith("```"):
            if table and rows and rows[-1]:
                rows.append([])
            continue
        if "|" in line:
            cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line.removeprefix("|").removesuffix("|"))]
            if len(cells) <= MAX_COLUMNS and not all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells):
                rows.append(cells)
        elif not table:
            rows.append([line.lstrip("# ").removeprefix("- ")])
    return rows or (plain_table_rows(content) if table else [])


def plain_header(line: str) -> list[str]:
    words = line.split()
    cells = []
    position = 0
    while position < len(words):
        for end in range(min(position + 6, len(words)), position, -1):
            candidate = " ".join(words[position:end])
            if label(candidate) in GLM_HEADER_ALIASES:
                cells.append(candidate)
                position = end
                break
        else:
            return []
    fields = {GLM_HEADER_ALIASES[label(cell)] for cell in cells}
    return cells if {"code", "unit"}.issubset(fields) and "unit_price" in fields else []


def plain_table_rows(content: str) -> list[list[str]]:
    rows = []
    fields = []
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("```"):
            continue
        header = plain_header(line)
        if header:
            fields = [GLM_HEADER_ALIASES[label(cell)] for cell in header]
            rows.append(header)
            continue
        if not fields:
            continue
        cells = line.split()
        extra = len(cells) - len(fields)
        if extra > 0 and fields[:3] == ["code", "designation", "unit"]:
            # A nonnumeric unit anchors the end of a multiword designation.
            if parse_decimal(cells[2 + extra]) is not None:
                return []
            cells[1:2 + extra] = [" ".join(cells[1:2 + extra])]
        if len(cells) != len(fields):
            return []
        rows.append(cells)
    return rows
