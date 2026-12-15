import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
from unicodedata import normalize
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import TypeAdapter, ValidationError

from .checks import CRITICAL_FIELDS, normalize_code
from ..models.board import BoardLine
from ..models.statement import Anomaly, Line, StatementTotal
from ..models.types import DecimalValue, MAX_LINES
from ..schemas.documents import BoardExtraction, ExtractionResult


NUMERIC_FIELDS = CRITICAL_FIELDS[2:]
MAX_ROWS = 10000
MAX_COLUMNS = 120
MAX_UNCOMPRESSED_SIZE = 100 * 1024 * 1024
CURRENCY = re.compile(r"^(?:MAD|DHS|DH|EUR|USD|€|\$)\s*|\s*(?:MAD|DHS|DH|EUR|USD|€|\$)$", re.IGNORECASE)
DASHES = frozenset("-‐‑‒–—−")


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
        "family": ("famille", "famille de travaux"),
        "subfamily": ("s.famille", "sous-famille", "sous-famille de travaux"),
        "designation": ("désignation", "désignation des travaux", "désignation des ouvrages", "désignation des ouvrages et des prix", "libellé", "description", "prestation"),
        "unit": ("unité", "unité de mesure", "u", "un", "u.m."),
        "quantity": ("quantité", "quantité courante", "qté", "qte courante", "qté marché", "quantité marché", "quantité du marché", "quantité contractuelle"),
        "previous_quantity": ("quantité précédente", "qté précédente", "qté préc", "quantité antérieure", "qte précédente", "quantités précédentes", "quantité cumulée précédente"),
        "month_quantity": ("quantité du mois", "qté du mois", "qté mois", "quantité mois", "quantité mensuelle", "quantité de la période"),
        "cumulative_quantity": ("quantité cumulée", "qté cumulée", "qté cumul", "quantité cumul", "cumul des quantités", "quantité cumulée à ce jour"),
        "unit_price": ("pu", "pu ht", "pu htva", "pu ht dh", "pu dh ht", "prix", "prix unit", "prix unitaire", "prix unitaire ht", "prix unitaire htva", "prix unitaire hors taxes", "prix unitaire ht dh", "prix unitaire ht mad", "prix unitaire négocié"),
        "amount": ("montant ht", "montant htva", "montant ht dh", "montant dh ht", "montant ht tva", "montant hors taxes", "montant h.t. cumulé", "montant cumulé ht", "montant total ht", "montant ht cumulé"),
    }.items()
    for name in map(label, names)
}
TOTAL_LABELS = {"total", "totalht", "totaux", "soustitre", "soustotal", "totalgeneral", "totalttc"}
BOARD_REQUIRED_FIELDS = {"code", "quantity", "unit_price"}
BOARD_AMOUNT_TYPE = TypeAdapter(DecimalValue)
BOARD_ALIASES = ALIASES | {
    **{
        label(name): "quantity" for name in (
            "quantité déclarée", "qté déclarée", "quantité prévue", "qté prévue", "quantité contractuelle", "qté contractuelle",
        )
    },
    label("Prix unitaire (DH)"): "unit_price",
    label("Montant total (DH)"): "amount",
    label("Montant total HT (DH)"): "amount",
}
STATEMENT_FOOTERS = {
    **dict.fromkeys(("totalgeneral", "totalgeneralht", "totalgeneralhorstaxes"), "grand"),
    **dict.fromkeys((
        "total", "totalht", "totalhorstaxes", "totalhtdh", "totaldhht", "totalhtcumule",
        "montanttotalht", "montanttotalhorstaxes", "totalhttva", "totalhtva", "montanttotalhttva", "montanttotalhtva", "totaux",
    ), "total"),
    **dict.fromkeys(("totalpage", "totalhtpage", "totaldelapage", "totaldelapageht", "soustotal", "soustotalht"), "page"),
    **dict.fromkeys(("totalttc", "totalgeneralttc", "montanttotalttc", "soustitre", "tva", "montanttva", "totaltva"), "ignore"),
}
Footer = tuple[str, int | None, Decimal | None]


def is_table_header(columns: Mapping[str, int | None]) -> bool:
    return columns.get("code") is not None and sum(columns.get(key) is not None for key in NUMERIC_FIELDS) >= 3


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
        "family": text_cell(values.get("family")),
        "subfamily": text_cell(values.get("subfamily")),
        "designation": text_cell(designation),
        "unit": text_cell(values.get("unit")),
        "page": source.get("page"),
        **{field: parse_decimal(values.get(field)) for field in NUMERIC_FIELDS if field not in ("unit_price", "amount")},
        "unit_price": read_amount(values.get("unit_price")),
        "amount": read_amount(values.get("amount")),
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


def statement_footer(values: Mapping[str, object]) -> tuple[str, Decimal | None] | None:
    code = label(values.get("code"))
    if code and not code.startswith(("total", "soustotal", "montant", "tva", "soustitre")):
        return None
    amount = read_amount(values.get("amount"))
    cells = list(values.items())
    fragments = []
    for index, (field, cell) in enumerate(cells):
        if not isinstance(cell, str):
            continue
        prefix, separator, suffix = cell.partition(":")
        if separator and (scope := STATEMENT_FOOTERS.get(label(prefix))):
            continuation = [
                value for following_field, value in cells[index + 1:]
                if following_field != "amount" and isinstance(value, str) and value.strip()
            ]
            inline = read_amount(" ".join([suffix, *continuation]))
            if amount is not None and inline is not None and amount != inline:
                return scope, None
            return scope, inline if inline is not None else amount
        if field != "amount" and (fragment := label(cell)):
            fragments.append(fragment)
    for candidate in ["".join(fragments), *fragments]:
        if scope := STATEMENT_FOOTERS.get(candidate):
            return scope, amount
    return None


def statement_rows(
    result: ExtractionResult, rows: Iterable[tuple[int, dict[str, object]]], source: dict,
) -> Iterator[Footer]:
    for row_number, values in rows:
        if footer := statement_footer(values):
            scope, amount = footer
            if scope != "ignore":
                yield scope, source.get("page"), amount
            continue
        add_line(result, values, {**source, "row": row_number})


def extract_totals(footers: Iterable[Footer]) -> list[StatementTotal]:
    grand = []
    generic = []
    pages: dict[int, list[Decimal | None]] = {}
    for scope, page, amount in footers:
        if scope == "grand":
            grand.append(amount)
        elif scope == "total":
            generic.append((page, amount))
        elif page is not None:
            pages.setdefault(page, []).append(amount)

    generic_pages = {page for page, _ in generic}
    if (
        len(generic_pages) > 1 and None not in generic_pages
        and len(generic_pages) == len(generic) and generic_pages.isdisjoint(pages)
    ):
        # A single generic footer repeated across distinct pages is a page total.
        pages.update({page: [amount] for page, amount in generic if page is not None})
        generic = []

    declared = grand or [amount for _, amount in generic]
    scoped_totals = [(None, declared), *sorted(pages.items())] if declared else sorted(pages.items())
    totals = []
    for page, amounts in scoped_totals:
        try:
            total = StatementTotal(page=page, amount_ht=amounts[0] if len(amounts) == 1 else None)
        except ValidationError:
            total = StatementTotal(page=page, amount_ht=None)
        totals.append(total)
    return totals


def review_issue(message: str, evidence: dict, code: str | None = None) -> Anomaly:
    return Anomaly(code=code, rule="RM-07", severity="REVUE", message=message, evidence=evidence)


def text_cell(value: object) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if type(value) in (int, float):
        return str(value)
    return None


def parse_decimal(value: object) -> Decimal | None:
    if type(value) in (int, float, Decimal):
        parsed = Decimal(str(value))
        return parsed if parsed.is_finite() else None
    if not isinstance(value, str):
        return None

    raw = normalize("NFKC", value).strip()
    if raw in DASHES:
        return Decimal(0)
    raw = raw.replace("−", "-")
    sign = raw[:1] if raw.startswith(("-", "+")) else ""
    magnitude = raw[len(sign):].strip()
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


def read_amount(value: object) -> Decimal | None:
    return parse_decimal(CURRENCY.sub("", value.strip()) if isinstance(value, str) else value)


def extract_board(content: bytes) -> BoardExtraction:
    result = BoardExtraction(lines=[], issues=[])
    codes: Counter[str] = Counter()
    totals: dict[str, list[Decimal | None]] = {"grand": [], "total": []}
    with open_spreadsheet(content) as workbook:
        for sheet in workbook.worksheets:
            for number, cells in cell_table_rows(spreadsheet_rows(sheet), is_board_header, aliases=BOARD_ALIASES):
                if footer := statement_footer(cells):
                    scope, amount = footer
                    if scope in totals and len(totals[scope]) < 2 and ("amount" in cells or amount is not None):
                        raw = cells.get("amount")
                        totals[scope].append(board_amount(raw if type(raw) is float and amount is not None else amount))
                    continue
                add_board_line(result, codes, cells, f"Feuille « {sheet.title} », ligne {number}")
    duplicates = {code for code, count in codes.items() if count > 1}
    if duplicates:
        result.lines = [line for line in result.lines if normalize_code(line.code) not in duplicates]
        result.issues.append(f"{len(duplicates)} code(s) répété(s) dans le bordereau.")
    if not result.lines:
        result.issues.append("Renseignez une prestation avec les colonnes Code, Quantité et Prix unitaire (DH) ou Prix unitaire HT.")
    declared_totals = totals["grand"] or totals["total"]
    if len(declared_totals) > 1:
        result.warnings.append("Plusieurs totaux HT figurent dans le bordereau. Vérifiez le total général.")
    elif declared_totals:
        result.total_ht = declared_totals[0]
        if result.total_ht is None:
            result.warnings.append("La valeur du total général est absente ou illisible dans le classeur.")
    return result


def is_board_header(columns: Mapping[str, int | None]) -> bool:
    # Recognize incomplete headers to report invalid lines instead of silently skipping a price table.
    return "code" in columns and len(BOARD_REQUIRED_FIELDS.intersection(columns)) >= 2


def board_amount(value: object) -> Decimal | None:
    amount = parse_decimal(CURRENCY.sub("", value.strip()) if isinstance(value, str) else value)
    if amount is None:
        return None
    if type(value) is float and amount.adjusted() < 12 and amount.as_tuple().exponent < -6:
        # Excel formula caches may contain trailing digits from binary floating-point arithmetic.
        amount = amount.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    try:
        return BOARD_AMOUNT_TYPE.validate_python(amount)
    except ValidationError:
        return None


def add_board_line(result: BoardExtraction, codes: Counter[str], cells: dict, location: str) -> None:
    code = text_cell(cells.get("code"))
    designation = text_cell(cells.get("designation"))
    if label(code) in TOTAL_LABELS or (not code and label(designation) in TOTAL_LABELS):
        return
    if not code and cells.get("unit_price") in ("", None) and cells.get("quantity") in ("", None):
        return
    if code:
        codes[normalize_code(code)] += 1
    raw_amount = cells.get("amount")
    amount_ht = board_amount(raw_amount)
    try:
        line = BoardLine(
            code=code, designation=(designation or "")[:512] or None,
            unit=(text_cell(cells.get("unit")) or "")[:50] or None,
            quantity=parse_decimal(cells.get("quantity")), unit_price=read_amount(cells.get("unit_price")), amount_ht=amount_ht,
        )
    except ValidationError:
        if len(result.issues) < MAX_LINES:
            result.issues.append(f"{location}. Vérifiez le code, la quantité et le prix unitaire HT.")
        return
    if len(result.lines) >= MAX_LINES:
        raise DocumentReadError(f"Le bordereau dépasse la limite de {MAX_LINES} lignes.")
    result.lines.append(line)
    if raw_amount not in ("", None) and amount_ht is None:
        result.warnings.append(f"{location}. Vérifiez le montant total de la prestation.")


def extract_xlsx(content: bytes) -> ExtractionResult:
    result = ExtractionResult(lines=[], issues=[])
    with open_spreadsheet(content) as workbook:
        result.totals = extract_totals(
            footer
            for sheet in workbook.worksheets
            for footer in statement_rows(result, cell_table_rows(spreadsheet_rows(sheet)), {"worksheet": sheet.title})
        )
    if not result.lines:
        result.issues.append(review_issue("Aucune ligne de décompte n’a été reconnue dans le classeur.", {}))
    return result


@contextmanager
def open_spreadsheet(content: bytes):
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            if len(entries) > 2048 or sum(entry.file_size for entry in entries) > MAX_UNCOMPRESSED_SIZE:
                raise DocumentReadError("Le classeur dépasse la taille décompressée autorisée.")
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True, keep_links=False)
        try:
            if len(workbook.worksheets) > 50:
                raise DocumentReadError("Le classeur comporte trop de feuilles.")
            yield workbook
        finally:
            workbook.close()
    except DocumentReadError:
        raise
    except (BadZipFile, InvalidFileException, KeyError, OSError, SyntaxError, ValueError) as error:
        raise DocumentReadError("Le fichier XLSX est illisible ou endommagé.") from error


def spreadsheet_rows(sheet):
    for row_number, row in enumerate(sheet.iter_rows(max_col=MAX_COLUMNS), start=1):
        if row_number > MAX_ROWS:
            raise DocumentReadError(f"Une feuille dépasse la limite de {MAX_ROWS} lignes.")
        yield [spreadsheet_value(cell) for cell in row]


def spreadsheet_value(cell):
    value = cell.value
    if type(value) in (int, float):
        number_format = cell.number_format or ""
        if re.fullmatch(r"0+", number_format) and type(value) is int and value >= 0:
            return str(value).zfill(len(number_format))
        if re.fullmatch(r"0+(?:[.,]0+)?%", number_format):
            return f"{Decimal(str(value)) * 100:f}%"
    return value


def cell_table_rows(
    rows: Iterable[Sequence[object]], has_header: Callable[[dict[str, int | None]], bool] = is_table_header,
    *, aliases: Mapping[str, str] = ALIASES,
) -> Iterator[tuple[int, dict[str, object]]]:
    columns: dict[str, int | None] = {}
    for row_number, cells in enumerate(rows, start=1):
        if not cells:
            columns = {}
            continue
        header = cell_columns(cells, aliases)
        if has_header(header):
            columns = header
        elif columns:
            yield row_number, {
                field: cells[index] if index is not None and index < len(cells) else None
                for field, index in columns.items()
            }


def cell_columns(cells: Sequence[object], aliases: Mapping[str, str]) -> dict[str, int | None]:
    header: dict[str, int | None] = {}
    for index, cell in enumerate(cells):
        if field := aliases.get(label(cell)):
            header[field] = None if field in header else index
    return header
