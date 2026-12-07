import re
from datetime import datetime

from pydantic import ValidationError

from .extraction import label, read_amount
from .schemas import InvoiceItem


NUMBER_LABEL = r"(?:n\s*[°ºo.]|numéro|numero)\s*(?:de\s+)?facture"
DATE_VALUE = r"(?:\d{1,2}[/.-]\d{1,2}[/.-]\d{4}|\d{4}-\d{2}-\d{2})"
IDENTITY_HEADER = re.compile(rf"code\s+{NUMBER_LABEL}\s+date(?: de facture)?", re.IGNORECASE)
IDENTITY_VALUES = re.compile(rf"(\S+)\s+(\S+)\s+({DATE_VALUE})")
DOCUMENT_TITLE = re.compile(r"facture(?:\s+(?:de\s+)?travaux)?", re.IGNORECASE)
LEADING_CLIENT = re.compile(r"client\s*[:：]\s*(.*)", re.IGNORECASE)
CLIENT_FIELDS = {"projet": "project", "ice": "client_ice", "adresse": "client_address"}
INVOICE_IDENTITY = {
    "code": r"code(?:\s+(?:du\s+)?marché)?",
    "number": NUMBER_LABEL,
    "date": r"date(?:\s+de\s+facture)?",
}
ITEM_HEADER = re.compile(r"d[ée]signation\s+montant\s+(?:h\.?\s*t\.?|hors taxes)", re.IGNORECASE)
ITEM_AMOUNT = re.compile(
    r"(?<!\S)([-+−]?(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[,.]\d{1,6})?)\s*(?:DH[S]?|MAD)?$",
    re.IGNORECASE,
)
TOTAL_PREFIXES = ("total", "soustotal", "tva", "restearegl", "resteapayer", "arrete", "netapayer")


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
        if client := LEADING_CLIENT.fullmatch(text):
            in_client = True
            if client[1]:
                result.setdefault("client", client[1][:512])
            continue
        if DOCUMENT_TITLE.fullmatch(text):
            result["document_type"] = text
            in_client = False
        elif IDENTITY_HEADER.fullmatch(text):
            in_client = False
            if index + 1 < len(lines) and (values := IDENTITY_VALUES.fullmatch(lines[index + 1])):
                result.update(code=values[1][:100], number=values[2][:100])
                if date := printed_date(values[3]):
                    result["date"] = date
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
            if match := re.fullmatch(rf"{marker}\s*:\s*(.+)", text, re.IGNORECASE):
                value = printed_date(match[1]) if field == "date" else match[1][:100]
                if value is not None:
                    result.setdefault(field, value)
    return result


def invoice_items(lines: list[str]) -> list[InvoiceItem]:
    items = []
    pending = []
    in_items = False
    for text in lines:
        if ITEM_HEADER.fullmatch(text):
            in_items = True
            pending.clear()
        elif in_items and label(text).startswith(TOTAL_PREFIXES):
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
    return items


def invoice_text(rows: list[list[str]]) -> tuple[dict[str, str], list[InvoiceItem]]:
    lines = [" ".join(cell.strip() for cell in row if cell.strip()) for row in rows]
    populated = [line for line in lines if line]
    return invoice_identity(populated), invoice_items(populated)
