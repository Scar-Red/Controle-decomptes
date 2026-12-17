import re
from datetime import datetime

from pydantic import ValidationError

from .extraction import DASHES, label, read_amount
from ..models.invoice import InvoiceItem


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


def invoice_items(lines: list[str]) -> list[InvoiceItem]:
    items = []
    pending = []
    in_items = False
    for text in lines:
        if ITEM_HEADER.fullmatch(text):
            in_items = True
            pending.clear()
        elif in_items and label(text).startswith(TOTAL_PREFIXES):
            if pending:
                items.append(InvoiceItem(designation=" ".join(pending)[:1000]))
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
                try:
                    items.append(InvoiceItem(designation=designation[:1000], amount_ht=read_amount(amount[1])))
                except ValidationError:
                    items.append(InvoiceItem(designation=designation[:1000]))
        elif service := SERVICE_LABEL.fullmatch(text):
            items.append(InvoiceItem(designation=service[1][:1000]))
    if pending:
        items.append(InvoiceItem(designation=" ".join(pending)[:1000]))
    return items


def invoice_text(rows: list[list[str]]) -> tuple[dict[str, str], list[InvoiceItem]]:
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
