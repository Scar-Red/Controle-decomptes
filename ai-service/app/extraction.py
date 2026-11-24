import re
from decimal import Decimal, InvalidOperation
from io import BytesIO
from unicodedata import normalize
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError

from .checks import CRITICAL_FIELDS
from .schemas import Anomaly, ExtractionResult, Line, MAX_LINES


NUMERIC_FIELDS = CRITICAL_FIELDS[2:]
MAX_ROWS = 10000
MAX_COLUMNS = 120
MAX_UNCOMPRESSED_SIZE = 100 * 1024 * 1024


class DocumentReadError(ValueError):
    pass


def label(value: object) -> str:
    if not isinstance(value, str):
        return ""
    ascii_text = normalize("NFKD", value.casefold()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "", ascii_text)


ALIASES = {
    name: field
    for field, names in {
        "code": ("code", "code article", "code prestation", "code ouvrage", "n° prix", "n° de prix", "n° de poste"),
        "designation": ("désignation", "désignation des travaux", "désignation des ouvrages", "libellé", "description", "prestation"),
        "unit": ("unité", "unité de mesure", "u", "un", "u.m."),
        "quantity": ("quantité", "quantité courante", "qté", "qte courante"),
        "previous_quantity": ("quantité précédente", "qté précédente", "qté préc", "quantité antérieure", "qte précédente", "quantités précédentes"),
        "month_quantity": ("quantité du mois", "qté du mois", "qté mois", "quantité mois", "quantité mensuelle"),
        "cumulative_quantity": ("quantité cumulée", "qté cumulée", "qté cumul", "quantité cumul", "cumul des quantités"),
        "unit_price": ("pu", "pu ht", "pu ht dh", "prix", "prix unit", "prix unitaire", "prix unitaire ht", "prix unitaire hors taxes"),
        "amount": ("montant ht", "montant ht dh", "montant hors taxes", "montant h.t. cumulé", "montant cumulé ht", "montant total ht", "montant ht cumulé"),
    }.items()
    for name in map(label, names)
}
TOTAL_LABELS = {"total", "totalht", "totaux", "soustitre", "soustotal", "totalgeneral", "totalttc"}


def is_table_header(columns: dict[str, int]) -> bool:
    return "code" in columns and len(set(columns).intersection(NUMERIC_FIELDS)) >= 3


def add_line(result: ExtractionResult, values: dict[str, object], source: dict) -> None:
    code, designation = values.get("code"), values.get("designation")
    if label(code) in TOTAL_LABELS or (code in (None, "") and label(designation) in TOTAL_LABELS):
        return
    if code in (None, "") and all(values.get(field) in (None, "") for field in NUMERIC_FIELDS):
        return
    if len(result.lines) >= MAX_LINES:
        raise DocumentReadError(f"Le décompte dépasse la limite de {MAX_LINES} lignes.")

    parsed = {
        "code": text_cell(code),
        "designation": text_cell(designation),
        "unit": text_cell(values.get("unit")),
        **{field: parse_decimal(values.get(field)) for field in NUMERIC_FIELDS},
    }
    try:
        line = Line.model_validate(parsed)
    except ValidationError as error:
        for item in error.errors():
            parsed[item["loc"][0]] = None
        line = Line.model_validate(parsed)
    missing = [field for field in CRITICAL_FIELDS if getattr(line, field) in (None, "")]
    result.lines.append(line)
    if missing:
        result.issues.append(review_issue(
            "Valeurs absentes ou illisibles à confirmer.",
            {**source, "line": len(result.lines), "fields": missing},
            code=line.code,
        ))


def review_issue(message: str, evidence: dict, code: str | None = None) -> Anomaly:
    return Anomaly(code=code, rule="RM-07", severity="REVUE", message=message, evidence=evidence)


def text_cell(value: object) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if type(value) in (int, float):
        return str(value)
    return None


def parse_decimal(value: object) -> Decimal | None:
    if type(value) in (int, float):
        return Decimal(str(value))
    if not isinstance(value, str):
        return None

    raw = normalize("NFKC", value).strip().replace("−", "-")
    sign = raw[:1] if raw.startswith(("-", "+")) else ""
    magnitude = raw[len(sign):]
    separator = ""
    if "," in magnitude and "." in magnitude:
        separator = "," if magnitude.rindex(",") > magnitude.rindex(".") else "."
    elif magnitude.count(",") == 1:
        separator = ","
    elif magnitude.count(".") == 1:
        separator = "."

    whole, fraction = magnitude, ""
    if separator:
        whole, fraction = magnitude.rsplit(separator, maxsplit=1)
        if not re.fullmatch(r"[0-9]+", fraction):
            return None
    if not re.fullmatch(r"[0-9]+", whole):
        grouping = re.fullmatch(r"[0-9]{1,3}([ ,.])[0-9]{3}(?:\1[0-9]{3})*", whole)
        if not grouping or grouping[1] == separator:
            return None
        whole = whole.replace(grouping[1], "")
    try:
        return Decimal(f"{sign}{whole}.{fraction}" if separator else f"{sign}{whole}")
    except InvalidOperation:
        return None


def extract_xlsx(content: bytes) -> ExtractionResult:
    result = ExtractionResult(lines=[], issues=[])
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            if len(entries) > 2048 or sum(entry.file_size for entry in entries) > MAX_UNCOMPRESSED_SIZE:
                raise DocumentReadError("Le classeur dépasse la taille décompressée autorisée.")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
        try:
            if len(workbook.worksheets) > 50:
                raise DocumentReadError("Le classeur comporte trop de feuilles.")
            for sheet in workbook.worksheets:
                columns = {}
                for row_number, row in enumerate(sheet.iter_rows(max_col=MAX_COLUMNS, values_only=True), start=1):
                    if row_number > MAX_ROWS:
                        raise DocumentReadError(f"Une feuille dépasse la limite de {MAX_ROWS} lignes.")
                    header = {}
                    duplicates = set()
                    for index, cell in enumerate(row):
                        field = ALIASES.get(label(cell))
                        if field:
                            if field in header:
                                duplicates.add(field)
                            header[field] = index
                    if is_table_header(header):
                        # An ambiguous header leaves that field blank for manual review.
                        columns = {field: index for field, index in header.items() if field not in duplicates}
                    elif columns:
                        add_line(result, {field: row[index] for field, index in columns.items()}, {
                            "worksheet": sheet.title, "row": row_number,
                        })
        finally:
            workbook.close()
    except (BadZipFile, InvalidFileException, KeyError, OSError, SyntaxError) as error:
        raise DocumentReadError("Le fichier XLSX est illisible ou endommagé.") from error
    if not result.lines:
        result.issues.append(review_issue("Aucune ligne de décompte n’a été reconnue dans le classeur.", {}))
    return result
