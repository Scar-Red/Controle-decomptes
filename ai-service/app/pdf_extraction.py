import csv
import os
import shutil
import subprocess
from bisect import bisect_right
from contextlib import closing
from dataclasses import dataclass
from io import BytesIO, StringIO
from threading import Lock
from time import monotonic

import pypdfium2 as pdfium

from .extraction import (
    ALIASES,
    DocumentReadError,
    add_line,
    is_table_header,
    label,
    review_issue,
)
from .schemas import ExtractionResult


MAX_PAGES = 50
MAX_CHARACTERS_PER_PAGE = 40000
MAX_OCR_SECONDS = 20
PDFIUM_LOCK = Lock()


@dataclass(frozen=True)
class Word:
    text: str
    x: float
    y: float
    right: float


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


def ocr_rows(page: pdfium.PdfPage, executable: str, seconds: float) -> list[list[Word]]:
    buffer = BytesIO()
    width, height = page.get_size()
    scale = min(2.5, 2500 / max(width, height))
    with closing(page.render(scale=scale)) as bitmap:
        with bitmap.to_pil() as image:
            image.save(buffer, format="PNG")
    command = [executable, "stdin", "stdout", "-l", os.environ.get("OCR_LANGUAGE", "fra"), "--psm", "11", "tsv"]
    output = subprocess.run(command, input=buffer.getvalue(), capture_output=True, timeout=seconds, check=True)

    words = []
    for row in csv.DictReader(StringIO(output.stdout.decode("utf-8")), delimiter="\t"):
        if row["level"] != "5" or not row["text"].strip():
            continue
        x = int(row["left"])
        y = int(row["top"]) + int(row["height"]) / 2
        words.append(Word(row["text"], x / scale, y / scale, (x + int(row["width"])) / scale))
    return group_rows(words, tolerance=4.0)


def header_columns(words: list[Word]) -> list[tuple[str, float, float]]:
    columns = []
    position = 0
    while position < len(words):
        for end in range(min(position + 6, len(words)), position, -1):
            field = ALIASES.get(label(" ".join(word.text for word in words[position:end])))
            if field:
                columns.append((field, words[position].x, words[end - 1].right))
                position = end
                break
        else:
            position += 1
    return columns


def read_table(result: ExtractionResult, rows: list[list[Word]], page_number: int) -> bool:
    columns: list[tuple[str, float, float]] = []
    for row_number, words in enumerate(rows, start=1):
        candidate = header_columns(words)
        header = {field: index for index, (field, _, _) in enumerate(candidate)}
        if is_table_header(header):
            columns = candidate
        elif columns:
            boundaries = [
                (previous[2] + following[1]) / 2 for previous, following in zip(columns, columns[1:])
            ]
            cells: list[list[str]] = [[] for _ in columns]
            for word in words:
                index = bisect_right(boundaries, (word.x + word.right) / 2)
                cells[index].append(word.text)
            values: dict[str, str | None] = {}
            for (field, _, _), cell in zip(columns, cells):
                # Duplicate column headings make all values for that field uncertain.
                values[field] = None if field in values else " ".join(cell)
            add_line(result, values, {"page": page_number, "row": row_number})
    return bool(columns)


def extract_pdf(content: bytes) -> ExtractionResult:
    result = ExtractionResult(lines=[], issues=[])
    executable = shutil.which("tesseract")
    deadline = monotonic() + MAX_OCR_SECONDS
    # PDFium is not thread-safe, even when operations involve separate documents.
    with PDFIUM_LOCK:
        try:
            with pdfium.PdfDocument(content) as document:
                if len(document) > MAX_PAGES:
                    raise DocumentReadError(f"Le document PDF dépasse la limite de {MAX_PAGES} pages.")
                for index in range(len(document)):
                    page_number = index + 1
                    with closing(document[index]) as page:
                        if read_table(result, native_rows(page), page_number):
                            continue
                        remaining = deadline - monotonic()
                        if executable and remaining > 0:
                            try:
                                rows = ocr_rows(page, executable, remaining)
                            except (OSError, ValueError, subprocess.SubprocessError):
                                rows = []
                            if read_table(result, rows, page_number):
                                result.issues.append(review_issue(
                                    "Les valeurs lues par OCR sur cette page doivent être confirmées.",
                                    {"page": page_number},
                                ))
                                continue
                        result.issues.append(review_issue(
                            "Aucun tableau reconnu sur cette page. Vérifiez le document et complétez la saisie.",
                            {"page": page_number},
                        ))
        except (pdfium.PdfiumError, OSError) as error:
            raise DocumentReadError("Le PDF est illisible, chiffré ou endommagé.") from error
    if not result.lines and not result.issues:
        result.issues.append(review_issue("Aucune ligne de décompte n’a été reconnue dans le PDF.", {}))
    return result
