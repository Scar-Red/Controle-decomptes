"""Lecture en mémoire des identifiants, prestations et totaux d’une facture."""

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import datetime
from decimal import Decimal
from unicodedata import normalize

from pydantic import ValidationError

from .extraction import CURRENCY, open_spreadsheet, parse_decimal, spreadsheet_rows
from .pdf_extraction import PageRows, document_pages
from ..schemas.documents import InvoiceExtraction


DASHES = frozenset("-‐‑‒–—−")
InvoiceRow = dict[str, str | Decimal | None]


def label(value: object) -> str:
    if not isinstance(value, str):
        return ""
    ascii_text = normalize("NFKD", value.casefold()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "", ascii_text)


def read_amount(value: object) -> Decimal | None:
    return parse_decimal(CURRENCY.sub("", value.strip()) if isinstance(value, str) else value)


NUMBER_LABEL = r"(?:n\s*[°ºo.�]|num[ée]ro)\s*(?:de\s+(?:la\s+)?)?facture"
DATE_VALUE = r"(?:\d{1,2}[/.-]\d{1,2}[/.-]\d{4}|\d{4}-\d{2}-\d{2})"
IDENTIFIER = r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}"
CODE_LABEL = r"code(?:\s+(?:du\s+)?march[ée])?"
DATE_LABEL = r"date(?:\s+(?:de\s+(?:la\s+)?facture|d['’]émission))?"
IDENTITY_HEADER = re.compile(rf"{CODE_LABEL}\s+{NUMBER_LABEL}\s+{DATE_LABEL}", re.IGNORECASE)
IDENTITY_VALUES = re.compile(rf"({IDENTIFIER})\s+({IDENTIFIER})\s+({DATE_VALUE})")
DOCUMENT_TITLE = re.compile(r"facture(?:\s+(?:de\s+)?travaux)?", re.IGNORECASE)
WORKS_TITLE_END = re.compile(rf"(?:de\s+)?travaux(?:\s+{DATE_VALUE})?", re.IGNORECASE)
PARTY_LABEL = r"client|fournisseur|prestataire|vendeur|[ée]metteur|factur[ée]e? par|facture [ée]mise par"
PARTY = re.compile(rf"({PARTY_LABEL})(?:\s*[:：]\s*|\s+|$)(.*)", re.IGNORECASE)
PARTY_SPLIT = re.compile(rf"\s+(?=(?:{PARTY_LABEL})\s*[:：])", re.IGNORECASE)
CLIENT_FIELDS = {
    "projet": "project", "ice": "client_ice", "adresse": "client_address",
    "lot": "works_scope", "naturedestravaux": "works_scope",
}
INVOICE_IDENTITY = {
    "code": CODE_LABEL,
    "number": rf"(?:{NUMBER_LABEL}|facture\s+n\s*[°ºo.])",
    "date": DATE_LABEL,
}
ITEM_HEADER = re.compile(
    r"(?:d[ée]signation|description)(?: des (?:travaux|prestations))?\s+.*"
    r"(?:montant|prix total|total)\s+(?:h\.?\s*t\.?|hors taxes)(?:\s*\(?(?:DH|MAD)\)?)?",
    re.IGNORECASE,
)
ITEM_AMOUNT = re.compile(
    rf"(?<!\S)([-+−]?\s*(?:\d{{1,3}}(?:[ .\u00a0\u202f]\d{{3}})+|\d+)(?:[,.]\d{{1,6}})?"
    rf"|[{re.escape(''.join(sorted(DASHES)))}])\s*(?:DH[S]?|MAD)?$",
    re.IGNORECASE,
)
TOTAL_PREFIXES = ("total", "soustotal", "tva", "restearegl", "resteapayer", "arrete", "netapayer")
SERVICE_LABEL = re.compile(r"(?:prestation(?:s)?|d[ée]signation(?: des travaux)?)\s*[:：]\s*(.+)", re.IGNORECASE)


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


def printed_date(value: str) -> str | None:
    if not re.fullmatch(DATE_VALUE, value):
        return None
    for template in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, template).strftime("%d/%m/%Y")
        except ValueError:
            continue
    return None


def invoice_identity(lines: list[str]) -> dict[str, str]:
    result = {}
    in_client = False
    for index, text in enumerate(lines):
        if party := PARTY.fullmatch(text):
            in_client = label(party[1]) == "client"
            field = "client" if in_client else "supplier"
            value = party[2].strip()
            if not value and not in_client and index + 1 < len(lines):
                candidate = lines[index + 1]
                if (re.search(r"[A-Za-zÀ-ÿ]", candidate) and not PARTY.fullmatch(candidate)
                        and not DOCUMENT_TITLE.fullmatch(candidate) and ":" not in candidate):
                    value = candidate
            if value:
                result.setdefault(field, value[:512])
            continue
        if DOCUMENT_TITLE.fullmatch(text):
            result["document_type"] = text
            if label(text) == "facture" and any(WORKS_TITLE_END.fullmatch(line) for line in lines[index + 1:index + 3]):
                result["document_type"] = "FACTURE TRAVAUX"
            in_client = False
        elif IDENTITY_HEADER.fullmatch(text):
            in_client = False
            for count in (1, 2, 3):
                group = " ".join(lines[index + 1:index + 1 + count])
                if values := IDENTITY_VALUES.fullmatch(group):
                    number, date = identifier(values[2]), printed_date(values[3])
                    if number and date:
                        result.update(code=values[1], number=number, date=date)
                        break
        elif ITEM_HEADER.fullmatch(text):
            in_client = False
        elif in_client:
            prefix, separator, value = text.partition(":")
            if separator and (field := CLIENT_FIELDS.get(label(prefix))):
                if value.strip():
                    result.setdefault(field, value.strip()[:512])
            elif "client" not in result:
                result["client"] = text[:512]
            elif "project" in result and "client_ice" not in result and not separator:
                result.setdefault("works_scope", text[:512])

        for field, marker in INVOICE_IDENTITY.items():
            if match := re.fullmatch(rf"{marker}(?:\s*[:：]\s*|\s+|$)(.*)", text, re.IGNORECASE):
                raw = match[1].strip()
                if not raw and index + 1 < len(lines):
                    raw = lines[index + 1]
                value = printed_date(raw) if field == "date" else identifier(raw)
                if value is not None:
                    result.setdefault(field, value)
    return result


def identifier(value: str) -> str | None:
    if re.fullmatch(IDENTIFIER, value) and any(char.isdigit() for char in value):
        return value
    return None


def invoice_row(designation: str, amount: str | None = None) -> InvoiceRow:
    return {"designation": designation[:1000], "amount_ht": read_amount(amount)}


def invoice_items(lines: list[str]) -> list[InvoiceRow]:
    items = []
    pending = []
    in_items = False
    for text in lines:
        if ITEM_HEADER.fullmatch(text):
            in_items = True
            pending.clear()
        elif in_items and label(text).startswith(TOTAL_PREFIXES):
            if pending:
                items.append(invoice_row(" ".join(pending)))
            in_items = False
            pending.clear()
        elif in_items:
            amount = ITEM_AMOUNT.search(text)
            if not amount:
                pending.append(text)
                continue
            designation = " ".join((*pending, text[:amount.start()].strip())).strip()
            pending.clear()
            if designation:
                items.append(invoice_row(designation, amount[1]))
        elif service := SERVICE_LABEL.fullmatch(text):
            items.append(invoice_row(service[1]))
    if pending:
        items.append(invoice_row(" ".join(pending)))
    return items


def invoice_text(rows: list[list[str]]) -> tuple[dict[str, str], list[InvoiceRow]]:
    lines = [" ".join(cell.strip() for cell in row if cell.strip()) for row in rows]
    populated = join_invoice_headers([
        part for line in lines if line for part in (PARTY_SPLIT.split(line) if PARTY.fullmatch(line) else [line])
    ])
    return invoice_identity(populated), invoice_items(populated)


def join_invoice_headers(lines: list[str]) -> list[str]:
    """Rejoin known table headers when their cells were transcribed on separate lines."""
    joined = []
    next_line = 0
    for index, text in enumerate(lines):
        if index < next_line:
            continue
        for count in (1, 2, 3):
            header = " ".join(lines[index:index + count])
            if IDENTITY_HEADER.fullmatch(header) or ITEM_HEADER.fullmatch(header):
                text = header
                next_line = index + count
                break
        joined.append(text)
    return joined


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


def invoice_result(
    candidates: dict[str, list[tuple[int, Decimal]]], details: dict[str, str],
    items: list[InvoiceRow], issues: list[str],
) -> InvoiceExtraction:
    fields = {}
    for field, field_label in INVOICE_FIELDS.items():
        entries = candidates.get(field)
        if not entries:
            issues.append(f"{field_label} à renseigner ou à confirmer.")
            continue
        best_rank = max(rank for rank, _ in entries)
        values = {value for rank, value in entries if field == "vat_rate" or rank == best_rank}
        if len(values) == 1:
            fields[field] = values.pop()
        else:
            issues.append(f"{field_label} : plusieurs valeurs relevées, à confirmer.")

    # Ne perdre ni les désignations ni les autres montants si un nombre OCR dépasse les limites.
    data = {"fields": fields, "issues": issues, "details": details or None, "items": items}
    try:
        return InvoiceExtraction.model_validate(data)
    except ValidationError as error:
        for failure in error.errors():
            match failure["loc"]:
                case ("fields", field) if field in INVOICE_FIELDS:
                    fields[field] = None
                    issues.append(f"{INVOICE_FIELDS[field]} hors des limites de saisie.")
                case ("items", index, "amount_ht"):
                    items[index]["amount_ht"] = None
                case _:
                    raise
        return InvoiceExtraction.model_validate(data)
