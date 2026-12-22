import shutil
from contextlib import closing
from dataclasses import dataclass
from io import BytesIO
from time import monotonic

import pypdfium2 as pdfium
from PIL import Image
from pydantic import TypeAdapter, ValidationError

from ..schemas.documents import SynthesisRecord, export_decimal
from ..models.types import DecimalValue
from ..utils.statement_scan import png, rotate_scan, scan_rotation
from .extraction import DocumentReadError, label, read_amount
from .glm_ocr import GlmOcrError
from .pdf_extraction import GLM_PREVIEW_SECONDS, MAX_PAGES, PDFIUM_LOCK, ScanOcr, render_page, try_ocr_rows
from .remote_ocr import RemoteGlmOcr, ocr_batch_size


FIELDS = ("object", "percentage", "date_roll_up", "previous_roll_up", "situation_counts")
AMOUNT = TypeAdapter(DecimalValue)
HEADER_ALIASES = {
    "objet": "object", "object": "object", "designation": "object", "libelle": "object",
    "%": "percentage", "pourcentage": "percentage", "percentage": "percentage", "taux": "percentage",
    "cumuladate": "date_roll_up", "cumulaladate": "date_roll_up", "cumulactuel": "date_roll_up", "daterollup": "date_roll_up",
    "cumulprecedent": "previous_roll_up", "cumulanterieur": "previous_roll_up", "previousrollup": "previous_roll_up",
    "situationdecompte": "situation_counts", "situationdudecompte": "situation_counts", "situation": "situation_counts",
    "situationcounts": "situation_counts",
}


def header_columns(cells: list[str]) -> dict[str, int] | None:
    columns = {
        HEADER_ALIASES.get(cell.strip() if cell.strip() == "%" else label(cell)): index
        for index, cell in enumerate(cells)
    }
    return {field: columns[field] for field in FIELDS} if set(FIELDS) <= columns.keys() else None


def money(cell: str) -> str:
    value = cell.strip().removesuffix("%").strip()
    parsed = read_amount(value)
    if parsed is None:
        return ""
    try:
        return export_decimal(AMOUNT.validate_python(parsed))
    except ValidationError:
        return ""


def record(cells: list[str], columns: dict[str, int]) -> SynthesisRecord:
    values = {field: cells[index].strip() if index < len(cells) else "" for field, index in columns.items()}
    percentage = values["percentage"]
    if label(percentage) == "cb":
        percentage = "CB"
    else:
        percentage = money(percentage)
    return SynthesisRecord(
        object=values["object"], percentage=percentage,
        date_roll_up=money(values["date_roll_up"]),
        previous_roll_up=money(values["previous_roll_up"]),
        situation_counts=money(values["situation_counts"]),
    )


def separator_record() -> SynthesisRecord:
    return SynthesisRecord(**dict.fromkeys(FIELDS, ""))


@dataclass(frozen=True)
class GridRow:
    top: int
    bottom: int
    columns: tuple[int, ...]
    blank: bool


def positions(profile: Image.Image, threshold: int) -> list[int]:
    groups = []
    for index, value in enumerate(profile.get_flattened_data()):
        if value >= threshold:
            if not groups or index - groups[-1][-1] > 2:
                groups.append([])
            groups[-1].append(index)
    return [sum(group) // len(group) for group in groups]


def grids(page: Image.Image) -> list[list[GridRow]]:
    width, height = page.size
    ink = page.convert("L").point([255] * 155 + [0] * 101)
    horizontal = positions(
        ink.crop((width // 20, 0, width * 19 // 20, height)).resize((1, height), Image.Resampling.BOX), 145,
    )
    groups: list[list[GridRow]] = []
    group: list[GridRow] = []
    for top, bottom in zip(horizontal, horizontal[1:]):
        if 12 <= bottom - top <= height * 0.18:
            rule = ink.crop((0, top + 4, width, bottom - 4)).resize((width, 1), Image.Resampling.BOX)
            columns = positions(rule, 175)
        else:
            columns = []
        if len(columns) != 6 or columns[-1] - columns[0] < width * 0.55:
            if group:
                groups.append(group)
                group = []
            continue
        if group and (top != group[-1].bottom or
                      any(abs(a - b) > width * 0.01 for a, b in zip(columns, group[-1].columns))):
            groups.append(group)
            group = []
        blank = True
        for left, right in zip(columns, columns[1:]):
            cell = ink.crop((left + 5, top + 5, right - 5, bottom - 5))
            if cell.width > 0 and cell.height > 0 and cell.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0)) > 1:
                blank = False
                break
        group.append(GridRow(top, bottom, tuple(columns), blank))
    if group:
        groups.append(group)
    return [group for group in groups if len(group) >= 3]


def read_table(rows: list[list[str]], grid: list[GridRow] | None = None) -> list[SynthesisRecord] | None:
    for index, cells in enumerate(rows):
        columns = header_columns(cells)
        if columns:
            break
    else:
        return None
    data = []
    for row in rows[index + 1:]:
        if header_columns(row):
            continue
        # Un trait de séparation peut être transcrit comme une suite de soulignés.
        data.append(row if any(cell.strip().strip("_") for cell in row) else [])
        obj = label(row[columns["object"]]) if len(row) > columns["object"] else ""
        if obj.startswith("total") and "ttc" in obj:
            break
    if grid is None:
        return [record(row, columns) if any(cell.strip() for cell in row) else separator_record()
                for row in data]
    nonblank = [row for row in data if any(cell.strip() for cell in row)]
    body = grid[1:]
    if len(nonblank) != sum(not row.blank for row in body):
        return None
    read = iter(nonblank)
    return [separator_record() if row.blank else record(next(read), columns) for row in body]


def read_located_table(rows: list[list[str]], grid: list[GridRow]) -> list[SynthesisRecord] | None:
    """Les cellules sont déjà rattachées à leur ligne physique par leurs coordonnées."""
    if not rows or len(rows) != len(grid) or not (columns := header_columns(rows[0])):
        return None
    return [separator_record() if row.blank else record(cells, columns)
            for row, cells in zip(grid[1:], rows[1:])]


def crop_table(page: Image.Image, grid: list[GridRow]) -> tuple[bytes, tuple[int, int, int, int]]:
    bounds = (
        max(0, min(row.columns[0] for row in grid) - 5),
        max(0, grid[0].top - 5),
        min(page.width, max(row.columns[-1] for row in grid) + 5),
        min(page.height, grid[-1].bottom + 5),
    )
    return png(page.crop(bounds)), bounds


def fallback_rows(image: bytes, grid: list[GridRow], bounds: tuple[int, int, int, int]) -> list[list[str]]:
    executable = shutil.which("tesseract")
    if not executable:
        return []
    words = try_ocr_rows(image, 1.0, executable, 20)
    result = []
    for row in grid:
        cells = [[] for _ in FIELDS]
        for line in words:
            for word in line:
                if row.top < word.y + bounds[1] < row.bottom:
                    for column, (left, right) in enumerate(zip(row.columns, row.columns[1:])):
                        if left < word.x + bounds[0] < right:
                            cells[column].append(word.text)
                            break
        result.append([" ".join(cell) for cell in cells])
    return result


def read_individual_rows(page: Image.Image, grid: list[GridRow], reader: ScanOcr) -> list[SynthesisRecord] | None:
    if reader.glm is None:
        return None
    header = grid[0]
    left = max(0, header.columns[0] - 4)
    right = min(page.width, header.columns[-1] + 4)
    header_image = page.crop((left, header.top - 2, right, header.bottom + 2))
    images = []
    for row in grid[1:]:
        if row.blank:
            continue
        line = page.crop((left, row.top - 2, right, row.bottom + 2))
        combined = Image.new("RGB", (header_image.width, header_image.height + line.height), "white")
        combined.paste(header_image, (0, 0))
        combined.paste(line, (0, header_image.height))
        images.append(png(combined))
    seconds = reader.glm_deadline - monotonic()
    if seconds <= 0:
        raise GlmOcrError("Le délai OCR du document est dépassé.", 504)
    if isinstance(reader.glm, RemoteGlmOcr) and ocr_batch_size() > 1:
        transcripts = reader.glm.read_many(images, table=True, timeout=seconds, required=reader.force_glm)
    else:
        transcripts = []
        for image in images:
            remaining = reader.glm_deadline - monotonic()
            if remaining <= 0:
                raise GlmOcrError("Le délai OCR du document est dépassé.", 504)
            transcripts.append(reader.glm.read(image, table=True, timeout=remaining, required=reader.force_glm))
    parsed = [read_table(rows) for rows in transcripts]
    if any(rows is None or len(rows) > 1 for rows in parsed):
        return None
    ordered = iter(rows[0] if rows else separator_record() for rows in parsed)
    return [separator_record() if row.blank else next(ordered) for row in grid[1:]]


def extract_synthesis(content: bytes, *, strict_ocr: bool = False) -> list[SynthesisRecord]:
    reader = ScanOcr(bool, table=True, force_glm=strict_ocr, preview_seconds=GLM_PREVIEW_SECONDS)
    result = []
    try:
        with PDFIUM_LOCK:
            document = pdfium.PdfDocument(content)
        try:
            with PDFIUM_LOCK:
                count = len(document)
            if count > MAX_PAGES:
                raise DocumentReadError(f"Le document PDF dépasse la limite de {MAX_PAGES} pages.")
            for index in range(count):
                with PDFIUM_LOCK, closing(document[index]) as page:
                    image, _ = render_page(page)
                reader.rotation = scan_rotation(image, reader.orientation_tool, reader.rotation)
                image = rotate_scan(image, reader.rotation)
                with Image.open(BytesIO(image)) as page_image:
                    tables = grids(page_image)
                    for grid in tables:
                        cropped, bounds = crop_table(page_image, grid)
                        _, recognized, _ = reader.read(index + 1, cropped, 1.0, oriented=True)
                        extracted = read_table(recognized.cells or [], grid)
                        if extracted is None and not strict_ocr:
                            extracted = read_located_table(fallback_rows(cropped, grid, bounds), grid)
                        if extracted is None and len(grid) >= 8 and recognized.cells:
                            extracted = read_individual_rows(page_image, grid, reader)
                        if extracted is not None:
                            result.extend(extracted)
                        elif strict_ocr and len(grid) >= 8:
                            raise GlmOcrError("Le tableau de synthèse n’a pas été lu intégralement.", 502)
                    if not tables:
                        _, recognized, _ = reader.read(index + 1, image, 1.0, oriented=True)
                        result.extend(read_table(recognized.cells or []) or [])
        finally:
            with PDFIUM_LOCK:
                document.close()
    except (pdfium.PdfiumError, OSError) as error:
        raise DocumentReadError("Le PDF est illisible, chiffré ou endommagé.") from error
    return result
