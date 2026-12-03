import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from decimal import Decimal

from pydantic import ValidationError

from .checks import normalize_code
from .extraction import (
    CURRENCY,
    TOTAL_LABELS,
    DocumentReadError,
    label,
    open_spreadsheet,
    parse_decimal,
    read_amount,
    spreadsheet_rows,
    text_cell,
)
from .pdf_extraction import GLM_PREVIEW_SECONDS, PageRows, document_pages, table_rows
from .schemas import BoardExtraction, BoardLine, InvoiceExtraction, InvoiceFields, MAX_LINES


INVOICE_LABELS = {
    key: label_info
    for label_info, names in {
        ("amount_ht", 3): ("total HT", "total hors taxes", "montant total HT", "montant total hors taxes", "net HT", "net hors taxes", "total net HT"),
        ("amount_ht", 2): ("base imposable", "sous-total HT", "montant hors taxes", "hors taxes"),
        ("amount_ht", 1): ("montant HT", "HT"),
        ("vat_rate", 3): ("taux TVA", "taux de TVA", "taux taxe"),
        ("vat_amount", 3): ("montant TVA", "total TVA", "total de TVA", "total taxe", "montant de la TVA"),
        ("vat_amount", 2): ("TVA", "TVA due", "taxe sur la valeur ajoutée"),
        ("amount_ttc", 3): ("total TTC", "total toutes taxes comprises", "montant total TTC", "net TTC", "total à payer", "net à payer"),
        ("amount_ttc", 2): ("montant TTC", "TTC", "net à payer TTC"),
    }.items()
    for key in map(label, names)
}
INVOICE_FIELDS = {
    "amount_ht": "Montant total HT",
    "vat_rate": "Taux de TVA",
    "vat_amount": "Montant de TVA",
    "amount_ttc": "Montant total TTC",
}
BOARD_FIELDS = ("code", "designation", "unit", "unit_price")
RATE = re.compile(r"([+\-−]?\d+(?:[.,]\d+)?)\s*%")
AMOUNT_START = re.compile(r"(?<!\w)[+\-−]?\d")


def invoice_markers(row: list) -> Iterator[tuple[int, str, int, str]]:
    for index, cell in enumerate(row):
        if not isinstance(cell, str):
            continue
        raw = cell.strip()
        if "%" in raw and label(raw) == "tva":
            yield index, "vat_rate", 3, ""
            continue
        direct = INVOICE_LABELS.get(label(CURRENCY.sub("", raw)))
        if direct:
            yield index, *direct, ""
            continue
        amount = AMOUNT_START.search(raw)
        if amount:
            prefix = raw[:amount.start()].strip(" \t:;()")
            marker = INVOICE_LABELS.get(label(CURRENCY.sub("", prefix)))
            if marker:
                yield index, *marker, raw[amount.start():]


def invoice_candidates(rows: Iterable[list]) -> Iterator[tuple[str, int, Decimal]]:
    pending_columns = []
    for row in rows:
        markers = list(invoice_markers(row))
        if pending_columns and not markers:
            populated = [(field, rank, row[index]) for index, field, rank in pending_columns if index < len(row)]
            for field, rank, value in populated:
                yield from labeled_values(field, rank, [value])
        pending_columns = []
        for offset, (index, field, rank, inline) in enumerate(markers):
            next_index = markers[offset + 1][0] if offset + 1 < len(markers) else len(row)
            adjacent = [value for value in row[index + 1:next_index] if value not in ("", None)]
            values = [inline, *adjacent] if inline else adjacent
            if values:
                yield from labeled_values(field, rank, values)
        if len(markers) >= 2 and all(not inline for _, _, _, inline in markers):
            occupied = {index for index, _, _, _ in markers}
            if all(index in occupied or value in ("", None) for index, value in enumerate(row)):
                pending_columns = [(index, field, rank) for index, field, rank, _ in markers]


def labeled_values(field: str, rank: int, values: list) -> Iterator[tuple[str, int, Decimal]]:
    for value in values:
        if isinstance(value, str) and field in ("vat_rate", "vat_amount"):
            for match in RATE.finditer(value):
                rate = parse_decimal(match.group(1))
                if rate is not None:
                    yield "vat_rate", rank, rate
            if field == "vat_amount":
                value = RATE.sub("", value).strip(" \t:;()")
            elif "%" in value:
                continue
        parsed = read_amount(value)
        if parsed is not None:
            yield field, rank, parsed


def invoice_rows(rows: PageRows) -> Iterator[list[str]]:
    if rows.cells is not None:
        yield from rows.cells
        return
    for row in rows.words:
        cells = []
        previous_right = None
        for word in row:
            if previous_right is None or word.x - previous_right > 16:
                cells.append(word.text)
            else:
                cells[-1] += " " + word.text
            previous_right = word.right
        yield cells


def extract_invoice(
    content: bytes, extension: str, *, force_glm: bool = False, preview_seconds: int = GLM_PREVIEW_SECONDS,
) -> InvoiceExtraction:
    candidates = defaultdict(list)
    issues = []
    if extension == ".xlsx":
        with open_spreadsheet(content) as workbook:
            for sheet in workbook.worksheets:
                for field, rank, value in invoice_candidates(spreadsheet_rows(sheet)):
                    candidates[field].append((rank, value))
    else:
        for page, rows, used_ocr in document_pages(
            content, extension, lambda rows: any(invoice_candidates(invoice_rows(rows))), table=False, force_glm=force_glm,
            preview_seconds=preview_seconds,
        ):
            for field, rank, value in invoice_candidates(invoice_rows(rows)):
                candidates[field].append((rank, value))
            if used_ocr:
                issues.append(f"Page {page} : valeurs issues de {used_ocr} à confirmer.")

    fields = InvoiceFields()
    for field, field_label in INVOICE_FIELDS.items():
        entries = candidates[field]
        if entries:
            best_rank = max(rank for rank, _ in entries)
            values = {value for rank, value in entries if field == "vat_rate" or rank == best_rank}
            if len(values) == 1:
                try:
                    validated = InvoiceFields.model_validate({field: values.pop()})
                    setattr(fields, field, getattr(validated, field))
                    continue
                except ValidationError:
                    issues.append(f"{field_label} hors des limites de saisie.")
            else:
                issues.append(f"{field_label} : plusieurs valeurs relevées, à confirmer.")
        else:
            issues.append(f"{field_label} à renseigner ou à confirmer.")
    return InvoiceExtraction(fields=fields, issues=issues)


def extract_board(
    content: bytes, extension: str, *, force_glm: bool = False, preview_seconds: int = GLM_PREVIEW_SECONDS,
) -> BoardExtraction:
    result = BoardExtraction(lines=[], issues=[])
    codes = Counter()
    for page, rows, used_ocr in document_pages(
        content, extension, lambda rows: any(table_rows(rows, is_board_header)), force_glm=force_glm,
        preview_seconds=preview_seconds,
    ):
        previous_count = len(result.lines)
        for row_number, values in table_rows(rows, is_board_header):
            add_board_line(result, codes, values, f"Page {page}, ligne {row_number}")
        if used_ocr:
            result.ocr_pages.append(page)
        if previous_count == len(result.lines):
            result.issues.append(f"Page {page} : aucune ligne complète reconnue. Vérifiez le document original.")
    duplicates = {code for code, count in codes.items() if count > 1}
    if duplicates:
        result.lines = [item for item in result.lines if normalize_code(item.code) not in duplicates]
        result.issues.append(f"{len(duplicates)} code(s) répété(s). Les lignes correspondantes ont été écartées.")
    if not result.lines:
        result.issues.append("Aucune ligne complète et unique n’a été reconnue dans le bordereau.")
    return result


def is_board_header(fields: dict) -> bool:
    return all(field in fields for field in BOARD_FIELDS)


def add_board_line(result: BoardExtraction, codes: Counter, values: dict, location: str) -> None:
    cells = {field: values.get(field) for field in BOARD_FIELDS}
    if not any(value not in ("", None) for value in cells.values()):
        return
    code = text_cell(cells["code"])
    designation = text_cell(cells["designation"])
    if label(code) in TOTAL_LABELS or (not code and label(designation) in TOTAL_LABELS):
        return
    # Descriptive continuation lines without price or code are not board entries.
    if not code and cells["unit_price"] in ("", None):
        return
    if code:
        codes[normalize_code(code)] += 1
    try:
        line = BoardLine.model_validate({
            "code": code, "designation": designation, "unit": text_cell(cells["unit"]),
            "unit_price": read_amount(cells["unit_price"]),
        })
    except ValidationError:
        if len(result.issues) < MAX_LINES:
            result.issues.append(f"{location} : ligne incomplète ou prix unitaire illisible. Vérification requise.")
        return
    if len(result.lines) >= MAX_LINES:
        raise DocumentReadError(f"Le bordereau dépasse la limite de {MAX_LINES} lignes.")
    result.lines.append(line)
