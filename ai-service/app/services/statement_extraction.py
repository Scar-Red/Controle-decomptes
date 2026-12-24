"""Extraction des lignes, des reports de colonnes et des totaux d’un décompte."""

import re
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping
from decimal import Decimal

from pydantic import ValidationError

from . import pdf_extraction as pdf
from .checks import CRITICAL_FIELDS, normalize_code
from .extraction import (
    ALIASES, TOTAL_LABELS, DocumentReadError, cell_columns, cell_table_rows, label,
    open_spreadsheet, parse_decimal, read_amount, spreadsheet_rows, table_footer, text_cell,
)
from .glm_ocr import GLM_HEADER_ALIASES
from ..models.statement import Anomaly, Line, StatementTotal
from ..models.types import MAX_LINES
from ..schemas.documents import ExtractionResult


NUMERIC_FIELDS = CRITICAL_FIELDS[2:]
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


def statement_rows(
    result: ExtractionResult, rows: Iterable[tuple[int, dict[str, object]]], source: dict,
) -> Iterator[Footer]:
    for row_number, values in rows:
        if footer := table_footer(values):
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


def header_columns(words: list[pdf.Word]) -> list[tuple[str, float, float]]:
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


def word_table_rows(
    rows: list[list[pdf.Word]], has_header: Callable[[dict[str, int | None]], bool],
) -> Iterator[tuple[int, dict[str, str | None]]]:
    columns: list[tuple[str, float, float]] = []
    for row_number, words in enumerate(rows, start=1):
        candidate = header_columns(words)
        header: dict[str, int | None] = {}
        for index, (field, _, _) in enumerate(candidate):
            header[field] = None if field in header else index
        if has_header(header):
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
            yield row_number, values


def table_rows(
    rows: pdf.PageRows, has_header: Callable[[dict[str, int | None]], bool] = is_table_header,
) -> Iterator[tuple[int, dict[str, object]]]:
    if rows.cells is None:
        yield from word_table_rows(rows.words, has_header)
        return
    yield from cell_table_rows(rows.cells, has_header, aliases=GLM_HEADER_ALIASES)


def statement_header(rows: pdf.PageRows) -> list[str] | None:
    return next((cells for cells in reversed(rows.cells or []) if is_table_header(cell_columns(cells, GLM_HEADER_ALIASES))), None)


def statement_table_rows(rows: pdf.PageRows, prior_header: list[str] | None) -> Iterator[tuple[int, dict[str, object]]]:
    if rows.cells is None or prior_header is None:
        yield from table_rows(rows)
        return
    header_row = next((index for index, cells in enumerate(rows.cells) if is_table_header(cell_columns(cells, GLM_HEADER_ALIASES))), None)
    yield from continuation_rows(rows.cells[:header_row], prior_header)
    if header_row is not None:
        yield from table_rows(rows)


def continuation_rows(records: list[list[str]], prior_header: list[str]) -> Iterator[tuple[int, dict[str, object]]]:
    columns = cell_columns(prior_header, GLM_HEADER_ALIASES)
    code_column = columns.get("code")
    if code_column is None:
        return
    numeric_columns = [index for key, index in columns.items() if key in NUMERIC_FIELDS and index is not None]
    matching_rows = [(number, row) for number, row in enumerate(records, start=1) if len(row) == len(prior_header)]
    if not any(
        sum(read_amount(row[index]) is not None for index in numeric_columns) >= 4
        and re.fullmatch(r"[\w./-]+", normalize_code(row[code_column])) and any(char.isalnum() for char in row[code_column])
        for _, row in matching_rows
    ):
        return
    for number, row in matching_rows:
        values = {field: row[index] if index is not None else None for field, index in columns.items()}
        code = normalize_code(row[code_column])
        count = sum(read_amount(row[index]) is not None for index in numeric_columns)
        if table_footer(values) or (count >= 2 and (not code or re.fullmatch(r"[\w./-]+", code))):
            yield number, values


def extract_xlsx(content: bytes) -> ExtractionResult:
    result = ExtractionResult(lines=[], issues=[])
    with open_spreadsheet(content) as workbook:
        result.totals = extract_totals(
            footer
            for sheet in workbook.worksheets
            for footer in statement_rows(result, cell_table_rows(spreadsheet_rows(sheet), is_table_header), {"worksheet": sheet.title})
        )
    if not result.lines:
        result.issues.append(review_issue("Aucune ligne de décompte n’a été reconnue dans le classeur.", {}))
    return result


def extract_statement(
    content: bytes, extension: str, *, force_glm: bool = False,
    preview_seconds: int | None = None,
) -> ExtractionResult:
    if extension == ".xlsx":
        return extract_xlsx(content)
    result = ExtractionResult(lines=[], issues=[])
    footers = []
    prior_header = None
    for page_number, rows, used_ocr in pdf.document_pages(
        content, extension, lambda rows: any(statement_table_rows(rows, prior_header)),
        force_glm=force_glm, preview_seconds=preview_seconds,
    ):
        previous_count = len(result.lines)
        footers.extend(statement_rows(result, statement_table_rows(rows, prior_header), {"page": page_number}))
        if header := statement_header(rows):
            prior_header = header
        if used_ocr:
            result.issues.append(review_issue(
                f"Les valeurs lues par {used_ocr} sur cette page doivent être confirmées.",
                {"page": page_number, "ocr": used_ocr},
            ))
        if rows.incomplete:
            result.issues.append(review_issue("La lecture du tableau est partielle sur cette page.", {"page": page_number}))
        if previous_count == len(result.lines):
            result.issues.append(review_issue(
                "Aucun tableau reconnu sur cette page. Vérifiez le document et complétez la saisie.",
                {"page": page_number},
            ))
    if not result.lines and not result.issues:
        result.issues.append(review_issue("Aucune ligne de décompte n’a été reconnue dans le document.", {}))
    result.totals = extract_totals(footers)
    return result
