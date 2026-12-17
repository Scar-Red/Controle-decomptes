import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from decimal import Decimal

from pydantic import ValidationError

from .extraction import (
    CURRENCY,
    DASHES,
    label,
    open_spreadsheet,
    parse_decimal,
    read_amount,
    spreadsheet_rows,
)
from .invoice_details import invoice_text
from .pdf_extraction import PageRows, document_pages
from ..models.invoice import InvoiceDetails, InvoiceFields
from ..schemas.documents import InvoiceExtraction


INVOICE_PDF_OCR_SECONDS = 180
INVOICE_LABELS = {
    key: label_info
    for label_info, names in {
        ("amount_ht", 4): ("net HT", "net hors taxes", "total net HT", "net à payer HT", "net à régler HT"),
        ("amount_ht", 3): ("total HT", "total hors taxes", "montant total HT", "montant total hors taxes"),
        ("amount_ht", 2): ("base imposable", "sous-total HT", "montant hors taxes", "hors taxes"),
        ("amount_ht", 1): ("montant HT", "HT"),
        ("vat_rate", 3): ("taux TVA", "taux de TVA", "taux taxe"),
        ("vat_amount", 3): ("montant TVA", "total TVA", "total de TVA", "total taxe", "montant de la TVA"),
        ("vat_amount", 2): ("TVA", "TVA due", "taxe sur la valeur ajoutée"),
        ("amount_ttc", 3): (
            "total TTC", "total toutes taxes comprises", "montant total TTC", "net TTC",
            "total à payer", "net à payer", "reste à régler TTC", "reste à payer TTC", "net à régler TTC",
            "montant net à payer TTC", "total général TTC",
        ),
        ("amount_ttc", 2): ("montant TTC", "TTC", "net à payer TTC", "reste à régler"),
    }.items()
    for key in map(label, names)
}
INVOICE_FIELDS = {
    "amount_ht": "Montant total HT",
    "vat_rate": "Taux de TVA",
    "vat_amount": "Montant de TVA",
    "amount_ttc": "Montant total TTC",
}
RATE = re.compile(r"([+\-−]?\d+(?:[.,]\d+)?)\s*%")
AMOUNT_START = re.compile(r"(?<!\w)[+\-−]?\d")
AMOUNT_ROW = re.compile(rf"[{re.escape(''.join(sorted(DASHES)))}+\d.,%\s:;()]+")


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
            tail = CURRENCY.sub("", raw).rstrip().rsplit(maxsplit=1)[-1]
            yield index, *direct, tail if tail in DASHES else ""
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
        if all(value in ("", None) for value in row):
            continue
        markers = list(invoice_markers(row))
        if pending_columns and not markers:
            if len(pending_columns) == 1:
                _, field, rank = pending_columns[0]
                values = [cell for cell in row if cell not in ("", None)]
                text = CURRENCY.sub("", " ".join(str(cell) for cell in values)).strip()
                if AMOUNT_ROW.fullmatch(text):
                    yield from labeled_values(field, rank, values)
            else:
                for index, field, rank in pending_columns:
                    if index < len(row):
                        yield from labeled_values(field, rank, [row[index]])
        pending_columns = []
        for offset, (index, field, rank, inline) in enumerate(markers):
            next_index = markers[offset + 1][0] if offset + 1 < len(markers) else len(row)
            adjacent = [value for value in row[index + 1:next_index] if value not in ("", None)]
            values = [inline, *adjacent] if inline else adjacent
            readings = list(labeled_values(field, rank, values))
            yield from readings
            if len(markers) == 1 and not any(found == field for found, _, _ in readings):
                if all(value in ("", None) for value in row[:index]):
                    pending_columns = [(index, field, rank)]
        if len(markers) >= 2 and all(not inline for _, _, _, inline in markers):
            occupied = {index for index, _, _, _ in markers}
            if all(index in occupied or value in ("", None) for index, value in enumerate(row)):
                pending_columns = [(index, field, rank) for index, field, rank, _ in markers]


def labeled_values(field: str, rank: int, values: list) -> Iterator[tuple[str, int, Decimal]]:
    if len(values) > 1 and all(isinstance(value, str) for value in values):
        merged = " ".join(values)
        amount = RATE.sub("", merged).strip(" \t:;()") if field == "vat_amount" else merged
        if read_amount(amount) is not None:
            values = [merged]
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
    content: bytes, extension: str, *, force_glm: bool = False, preview_seconds: int | None = None,
) -> InvoiceExtraction:
    issues = []
    if extension == ".xlsx":
        with open_spreadsheet(content) as workbook:
            return build_invoice((spreadsheet_rows(sheet) for sheet in workbook.worksheets), issues, include_details=False)
    if extension == ".pdf" and not force_glm and preview_seconds is None:
        preview_seconds = INVOICE_PDF_OCR_SECONDS

    def pages(source_issues, *, recovery=False):
        for page, rows, used_ocr in document_pages(
            content, extension, lambda rows: any(invoice_candidates(invoice_rows(rows))), table=False, force_glm=force_glm,
            preview_seconds=preview_seconds, use_glm=not recovery,
        ):
            if used_ocr:
                source_issues.append(f"Page {page} : valeurs issues de {used_ocr} à confirmer.")
            yield invoice_rows(rows)

    candidates, details, items = collect_invoice(pages(issues))
    if not force_glm and (
        any(field not in candidates for field in ("amount_ht", "amount_ttc", "vat_amount"))
        or any(field not in details for field in ("client", "supplier", "code", "number", "date", "document_type"))
        or not items
    ):
        recovered_issues = []
        extra, extra_details, extra_items = collect_invoice(pages(recovered_issues, recovery=True))
        recovered_fields = {key: values for key, values in extra.items() if key not in candidates}
        recovered_details = {key: value for key, value in extra_details.items() if key not in details}
        if recovered_fields or recovered_details or (not items and extra_items):
            issues.extend(issue for issue in recovered_issues if issue not in issues)
            candidates.update(recovered_fields)
            details.update(recovered_details)
            items = items or extra_items
    return invoice_result(candidates, details, items, issues)


def collect_invoice(sources: Iterable[Iterable[list]], *, include_details: bool = True):
    candidates = defaultdict(list)
    details = {}
    items = []
    for source in sources:
        rows = list(source) if include_details else source
        if include_details:
            page_details, page_items = invoice_text(rows)
            for key, value in page_details.items():
                details.setdefault(key, value)
            items.extend(page_items)
        for field, rank, value in invoice_candidates(rows):
            candidates[field].append((rank, value))
    return candidates, details, items


def build_invoice(sources: Iterable[Iterable[list]], issues: list[str], *, include_details: bool = True) -> InvoiceExtraction:
    return invoice_result(*collect_invoice(sources, include_details=include_details), issues)


def invoice_result(candidates, details, items, issues) -> InvoiceExtraction:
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
    return InvoiceExtraction(
        fields=fields, issues=issues, details=InvoiceDetails(**details) if details else None, items=items,
    )
