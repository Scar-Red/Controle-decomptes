import csv
import os
import shutil
import subprocess
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field
from io import BytesIO, StringIO
from threading import Lock
from time import monotonic

import pypdfium2 as pdfium
from PIL import Image, ImageOps

from .extraction import DocumentReadError
from .glm_ocr import GlmOcr, GlmOcrError
from .remote_ocr import RemoteGlmOcr, ocr_batch_size
from ..utils.statement_scan import rotate_scan, scan_rotation, table_strips


MAX_PAGES = 50
MAX_CHARACTERS_PER_PAGE = 40000
TESSERACT_SECONDS = 20
GLM_DOCUMENT_SECONDS = 150
GLM_PAGE_SECONDS = 60
GLM_IMAGE_SECONDS = 160
GLM_PREVIEW_SECONDS = 600
GLM_IMAGE_PREVIEW_WITH_FALLBACK_SECONDS = 60
MAX_IMAGE_PIXELS = 32_000_000
MAX_RENDER_EDGE = 2500
IMAGE_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}
PDFIUM_LOCK = Lock()


@dataclass(frozen=True)
class Word:
    text: str
    x: float
    y: float
    right: float


@dataclass
class PageRows:
    words: list[list[Word]] = field(default_factory=list)
    cells: list[list[str]] | None = None
    incomplete: bool = False


def group_rows(tokens: list[Word], tolerance: float = 3.0) -> list[list[Word]]:
    rows: list[list[Word]] = []
    for token in sorted(tokens, key=lambda item: item.y):
        if not rows or token.y - rows[-1][0].y > tolerance:
            rows.append([token])
        else:
            rows[-1].append(token)
    for row in rows:
        row.sort(key=lambda item: item.x)
    return rows


def native_rows(page: pdfium.PdfPage) -> list[list[Word]]:
    tokens = []
    with closing(page.get_textpage()) as textpage:
        count = textpage.count_chars()
        if count > MAX_CHARACTERS_PER_PAGE:
            raise DocumentReadError("Une page PDF contient trop de caractères.")
        height = page.get_height()
        for index in range(count):
            character = chr(pdfium.raw.FPDFText_GetUnicode(textpage, index))
            if not character.isprintable() or character.isspace():
                continue
            try:
                left, bottom, right, top = textpage.get_charbox(index, loose=True)
            except pdfium.PdfiumError:
                continue
            if right > left:
                tokens.append(Word(character, left, height - (bottom + top) / 2, right))

    word_rows = []
    for character_row in group_rows(tokens):
        words: list[Word] = []
        for character in character_row:
            prior = words[-1] if words else None
            if prior and character.x - prior.right < 1.5:
                words[-1] = Word(prior.text + character.text, prior.x, prior.y, character.right)
            else:
                words.append(character)
        word_rows.append(words)
    return word_rows


def render_page(page: pdfium.PdfPage) -> tuple[bytes, float]:
    buffer = BytesIO()
    width, height = page.get_size()
    scale = min(2.5, MAX_RENDER_EDGE / max(width, height))
    with closing(page.render(scale=scale)) as bitmap:
        with bitmap.to_pil() as image:
            image.save(buffer, format="PNG", compress_level=1)
    return buffer.getvalue(), scale


def ocr_rows(image: bytes, scale: float, executable: str, seconds: float) -> list[list[Word]]:
    command = [executable, "stdin", "stdout", "-l", os.environ.get("OCR_LANGUAGE", "fra"), "--psm", "11", "tsv"]
    output = subprocess.run(command, input=image, capture_output=True, timeout=seconds, check=True)

    words = []
    for row in csv.DictReader(StringIO(output.stdout.decode("utf-8")), delimiter="\t"):
        value = row["text"].strip()
        if row["level"] != "5" or value in ("", "|", "│"):
            continue
        x = int(row["left"])
        y = int(row["top"]) + int(row["height"]) / 2
        words.append(Word(value, x / scale, y / scale, (x + int(row["width"])) / scale))
    return group_rows(words, tolerance=4.0)


def try_ocr_rows(image: bytes, scale: float, executable: str, seconds: float) -> list[list[Word]]:
    try:
        return ocr_rows(image, scale, executable, seconds)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return []


def normalize_image(content: bytes, extension: str) -> bytes:
    try:
        with Image.open(BytesIO(content), formats=[IMAGE_FORMATS[extension]]) as original:
            if original.width * original.height > MAX_IMAGE_PIXELS:
                raise DocumentReadError("L’image ne peut pas dépasser 32 mégapixels.")
            if getattr(original, "n_frames", 1) != 1:
                raise DocumentReadError("Sélectionnez une image fixe.")
            original.draft("RGB", (MAX_RENDER_EDGE, MAX_RENDER_EDGE))
            ImageOps.exif_transpose(original, in_place=True)
            original.thumbnail((MAX_RENDER_EDGE, MAX_RENDER_EDGE))
            with original.convert("RGBA") as foreground, Image.new("RGB", original.size, "white") as page:
                page.paste(foreground, mask=foreground.getchannel("A"))
                output = BytesIO()
                page.save(output, format="PNG", compress_level=1)
                return output.getvalue()
    except DocumentReadError:
        raise
    except Image.DecompressionBombError as error:
        raise DocumentReadError("L’image ne peut pas dépasser 32 mégapixels.") from error
    except (OSError, SyntaxError, ValueError) as error:
        raise DocumentReadError("L’image est illisible ou son contenu ne correspond pas à son format.") from error


def image_fallback_text(content: bytes, extension: str) -> str:
    executable = shutil.which("tesseract")
    if executable is None:
        return ""
    try:
        image = normalize_image(content, extension)
    except DocumentReadError:
        return ""
    rows = try_ocr_rows(image, 1.0, executable, TESSERACT_SECONDS)
    return "\n".join(" ".join(word.text for word in row) for row in rows)[:MAX_CHARACTERS_PER_PAGE].strip()


class ScanOcr:
    def __init__(
        self, usable: Callable[[PageRows], bool], *, table: bool, force_glm: bool,
        single_image: bool = False, preview_seconds: int | None = None, use_glm: bool = True,
    ):
        self.usable = usable
        self.table = table
        self.force_glm = force_glm
        self.executable = None if force_glm else shutil.which("tesseract")
        self.orientation_tool = shutil.which("tesseract") if table else None
        self.rotation = 0
        self.tesseract_budget = TESSERACT_SECONDS
        if force_glm:
            document_seconds = self.page_seconds = preview_seconds or GLM_PREVIEW_SECONDS
        elif preview_seconds is not None:
            document_seconds = self.page_seconds = preview_seconds
        elif single_image:
            document_seconds = self.page_seconds = GLM_IMAGE_SECONDS
        else:
            document_seconds, self.page_seconds = GLM_DOCUMENT_SECONDS, GLM_PAGE_SECONDS
        self.glm_deadline = monotonic() + document_seconds
        self.glm: GlmOcr | RemoteGlmOcr | None = None
        self.checked_model = not use_glm

    def read(
        self, page_number: int, image: bytes, scale: float,
        read_native: Callable[[], list[list[Word]]] | None = None,
        prepared_primary: PageRows | None = None, *, oriented: bool = False,
    ) -> tuple[int, PageRows, str | None]:
        if not self.checked_model:
            ocr_url = os.getenv("GLM_OCR_SERVICE_URL")
            self.glm = RemoteGlmOcr(ocr_url) if ocr_url else GlmOcr.connect()
            self.checked_model = True
        if self.force_glm and self.glm is None:
            raise GlmOcrError("GLM-OCR est indisponible. Vérifiez les poids Hugging Face installés localement.", 503)
        remaining = min(self.glm_deadline - monotonic(), self.page_seconds) if self.glm else 0
        if self.force_glm and remaining <= 0 and prepared_primary is None:
            raise GlmOcrError(f"Le délai OCR du document est dépassé avant la page {page_number}.", 504)
        if not oriented and prepared_primary is None and self.table and (
            remaining > 0 or (self.executable and self.tesseract_budget > 0)
        ):
            self.rotation = scan_rotation(image, self.orientation_tool, self.rotation)
            image = rotate_scan(image, self.rotation)
        remaining = min(remaining, self.glm_deadline - monotonic())
        if self.force_glm and remaining <= 0 and prepared_primary is None:
            raise GlmOcrError(f"Le délai OCR du document est dépassé avant la page {page_number}.", 504)
        if prepared_primary is not None or (self.glm is not None and remaining > 0):
            primary = prepared_primary if prepared_primary is not None else self.read_glm(self.glm, image, remaining)
            if self.force_glm or (primary.cells and self.usable(primary)):
                return page_number, primary, "GLM-OCR"
        fallback = PageRows()
        if self.executable and self.tesseract_budget > 0:
            start = monotonic()
            fallback.words = try_ocr_rows(image, scale, self.executable, self.tesseract_budget)
            self.tesseract_budget -= monotonic() - start
            if fallback.words and self.usable(fallback):
                return page_number, fallback, "Tesseract"
        native = PageRows(words=read_native()) if read_native is not None else PageRows()
        if sum(map(len, fallback.words)) > sum(map(len, native.words)) and not self.usable(native):
            return page_number, fallback, "Tesseract"
        return page_number, native, None

    def read_glm(self, glm: GlmOcr | RemoteGlmOcr, image: bytes, seconds: float) -> PageRows:
        parts = table_strips(image) if self.table else [image]
        if isinstance(glm, RemoteGlmOcr) and ocr_batch_size() > 1 and len(parts) > 1:
            batches = glm.read_many(parts, table=self.table, timeout=seconds, required=self.force_glm)
            return PageRows(cells=[row for batch in batches for row in batch], incomplete=not all(batches))
        deadline = monotonic() + seconds
        cells = []
        incomplete = False
        for part in parts:
            remaining = deadline - monotonic()
            if remaining <= 0:
                if self.force_glm and not cells:
                    raise GlmOcrError("GLM-OCR a dépassé le délai de réponse.", 504)
                incomplete = True
                break
            try:
                rows = glm.read(part, table=self.table, timeout=remaining, required=self.force_glm)
            except GlmOcrError:
                if not cells or len(parts) == 1:
                    raise
                rows = []
            incomplete |= not rows
            cells.extend(rows)
        return PageRows(cells=cells, incomplete=incomplete and len(parts) > 1)

    def prepare_remote_pages(self, pages: list[tuple[bytes, float]]) -> list[tuple[bytes, float, PageRows]]:
        self.glm = RemoteGlmOcr(os.environ["GLM_OCR_SERVICE_URL"])
        self.checked_model = True
        oriented = []
        images = []
        for image, scale in pages:
            if self.table:
                self.rotation = scan_rotation(image, self.orientation_tool, self.rotation)
                image = rotate_scan(image, self.rotation)
            parts = table_strips(image) if self.table else [image]
            oriented.append((image, scale, len(parts)))
            images.extend(parts)
        remaining = min(self.page_seconds, self.glm_deadline - monotonic())
        if remaining <= 0:
            if self.force_glm:
                raise GlmOcrError("Le délai OCR du document est dépassé.", 504)
            batches = [[] for _ in images]
        else:
            batches = self.glm.read_many(images, table=self.table, timeout=remaining, required=self.force_glm)
        offset = 0
        result = []
        for image, scale, count in oriented:
            children = batches[offset:offset + count]
            offset += count
            result.append((image, scale, PageRows(
                cells=[row for child in children for row in child], incomplete=count > 1 and not all(children),
            )))
        return result


def document_pages(
    content: bytes, extension: str, usable: Callable[[PageRows], bool], *, table: bool = True,
    force_glm: bool = False, preview_seconds: int | None = None, use_glm: bool = True,
) -> Iterator[tuple[int, PageRows, str | None]]:
    if extension in IMAGE_FORMATS:
        ocr = ScanOcr(
            usable, table=table, force_glm=force_glm, single_image=True, preview_seconds=preview_seconds, use_glm=use_glm,
        )
        image = normalize_image(content, extension)
        yield ocr.read(1, image, 1.0)
    else:
        yield from pdf_pages(
            content, usable, table=table, force_glm=force_glm, preview_seconds=preview_seconds, use_glm=use_glm,
        )


def pdf_pages(
    content: bytes, usable: Callable[[PageRows], bool], *, table: bool, force_glm: bool,
    preview_seconds: int | None = None, use_glm: bool = True,
) -> Iterator[tuple[int, PageRows, str | None]]:
    ocr = ScanOcr(usable, table=table, force_glm=force_glm, preview_seconds=preview_seconds, use_glm=use_glm)
    try:
        # Serialize PDFium calls without holding the lock during OCR inference.
        with PDFIUM_LOCK:
            document = pdfium.PdfDocument(content)
        try:
            with PDFIUM_LOCK:
                page_count = len(document)
            if page_count > MAX_PAGES:
                raise DocumentReadError(f"Le document PDF dépasse la limite de {MAX_PAGES} pages.")
            batch_size = ocr_batch_size() if use_glm and os.getenv("GLM_OCR_SERVICE_URL") else 1
            for start in range(0, page_count, batch_size):
                images = []
                for index in range(start, min(start + batch_size, page_count)):
                    with PDFIUM_LOCK, closing(document[index]) as page:
                        images.append(render_page(page))
                prepared = ocr.prepare_remote_pages(images) if len(images) > 1 else [
                    (image, scale, None) for image, scale in images
                ]
                for index, (image, scale, primary) in enumerate(prepared, start=start):
                    def read_native(page_index=index):
                        with PDFIUM_LOCK, closing(document[page_index]) as page:
                            return native_rows(page)

                    yield ocr.read(index + 1, image, scale, read_native if not force_glm and use_glm else None, primary)
        finally:
            with PDFIUM_LOCK:
                document.close()
    except (pdfium.PdfiumError, OSError) as error:
        raise DocumentReadError("Le PDF est illisible, chiffré ou endommagé.") from error
