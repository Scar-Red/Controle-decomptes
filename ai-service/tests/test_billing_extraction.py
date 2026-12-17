from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import Workbook

from app.controllers.invoices import INVOICE_CONTROL_PATH
from app.services.billing_extraction import build_invoice, extract_invoice
from app.services.glm_ocr import output_rows
from app.services.pdf_extraction import PageRows

from test_api import client, pdf


def workbook_bytes(rows, formats=None):
    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    for address, pattern in (formats or {}).items():
        sheet[address].number_format = pattern
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def upload(endpoint, content, extension="xlsx"):
    params = {"legacy_xlsx": "true"} if extension == "xlsx" else None
    response = client.post(endpoint, params=params, files={"file": ("document." + extension, content)})
    assert response.status_code == 200, response.text
    return response.json()


def test_invoice_preserves_fiscal_values_and_counts_xlsx_rate_as_percent():
    content = workbook_bytes([
        ("Facture fictive",), ("Montant HT", "1,50"),
        ("Net HT", "1 000,00 MAD"), ("Taux de TVA", 0.2), ("Montant TVA", "200,00 DH"),
        ("Total TTC", "1 200,00 DH"),
    ], {"B4": "0.0%"})
    result = upload(INVOICE_CONTROL_PATH, content)
    assert {key: result[key] for key in ("fields", "issues")} == {
        "fields": {"amount_ht": "1000.00", "vat_rate": "20.0", "vat_amount": "200.00", "amount_ttc": "1200.00"},
        "issues": [],
    }


def test_invoice_pdf_uses_labels_and_leaves_unprinted_ttc_unknown():
    content = pdf(rows=[
        ("Facture fictive",), ("Total HT :", "1 000,00 DH"),
        ("TVA (20 %)", "200,00 DH"),
    ], positions=(35, 200))
    result = upload(INVOICE_CONTROL_PATH, content, "pdf")
    assert result["fields"] == {
        "amount_ht": "1000.00", "vat_rate": "20", "vat_amount": "200.00", "amount_ttc": None,
    }
    assert len(result["issues"]) == 1


def test_invoice_marks_conflicting_totals_and_rates():
    result = upload(INVOICE_CONTROL_PATH, workbook_bytes([
        ("Total HT", "1000"), ("Total HT", "2000"),
        ("Taux TVA", "20%"), ("TVA 10%", "10"),
    ]))
    assert result["fields"]["amount_ht"] is None
    assert result["fields"]["vat_rate"] is None
    assert sum("plusieurs valeurs" in issue for issue in result["issues"]) == 2


def test_invoice_reads_summary_under_column_headers():
    result = upload(INVOICE_CONTROL_PATH, workbook_bytes([
        ("Total HT", "TVA %", "Montant TVA", "Total TTC"),
        (1000, "20%", 200, 1200),
    ]))
    assert {key: result[key] for key in ("fields", "issues")} == {
        "fields": {"amount_ht": "1000", "vat_rate": "20", "vat_amount": "200", "amount_ttc": "1200"},
        "issues": [],
    }


def test_invoice_extracts_work_details_from_the_scanned_layout():
    rows = [[line] for line in (
        "CLIENT : Entreprise exemple",
        "PROJET : Chantier nord",
        "GROS ŒUVRE",
        "ICE : 001234567890001",
        "FACTURE TRAVAUX",
        "CODE N° FACTURE DATE",
        "BAT12 F003 26/06/2025",
        "DESIGNATION MONTANT HT",
        "Travaux de gros œuvre (DP N°11) 5 000,00",
        "TOTAL HT 5 000,00 DH",
        "TVA 20% 1 000,00 DH",
        "RESTE A REGLER TTC 6 000,00 DH",
        "ICE : 999999999999999",
    )]
    result = build_invoice([rows], [])
    assert result.details.model_dump(exclude_none=True) == {
        "client": "Entreprise exemple", "project": "Chantier nord", "works_scope": "GROS ŒUVRE",
        "client_ice": "001234567890001", "document_type": "FACTURE TRAVAUX",
        "code": "BAT12", "number": "F003", "date": "26/06/2025",
    }
    assert result.items[0].model_dump(mode="json") == {
        "designation": "Travaux de gros œuvre (DP N°11)", "amount_ht": "5000.00",
    }
    assert result.fields.model_dump(mode="json") == {
        "amount_ht": "5000.00", "vat_rate": "20", "vat_amount": "1000.00", "amount_ttc": "6000.00",
    }


def test_invoice_mixed_ocr_keeps_text_around_tables_and_amounts_on_next_line():
    rows = output_rows(
        "CLIENT : Entreprise exemple\n"
        "<table><tr><th>CODE MARCHÉ</th><th>N° DE LA FACTURE</th><th>DATE D’ÉMISSION</th></tr></table>\n"
        "BAT123\nF003\n26/06/2025\n"
        "<table><tr><th>Désignation des travaux</th><th>Montant H.T. (DH)</th></tr>"
        "<tr><td>Terrassement</td><td>5 000,00</td></tr></table>\n"
        "TOTAL HT\n5 000,00 DH\nTVA 20 %\n1 000,00 DH\nNET À RÉGLER TTC\n6 000,00 DH",
        table=False,
    )
    result = build_invoice([rows], [])
    assert result.details.client == "Entreprise exemple"
    assert (result.details.code, result.details.number, result.details.date) == ("BAT123", "F003", "26/06/2025")
    assert result.items[0].designation == "Terrassement"
    assert result.fields.model_dump(mode="json") == {
        "amount_ht": "5000.00", "vat_rate": "20", "vat_amount": "1000.00", "amount_ttc": "6000.00",
    }


def test_invoice_reassembles_split_headers_and_reads_the_works_lot():
    rows = [[line] for line in (
        "CLIENT : Entreprise exemple", "PROJET : Chantier nord", "LOT : Travaux électriques",
        "ICE : 001234567890001", "CODE", "N° FACTURE", "DATE", "BAT12", "13/2025", "07/07/2025",
        "FACTURE TRAVAUX", "DESIGNATION", "MONTANT HT", "Travaux électriques", "1 200,50",
        "TOTAL HT", "1 200,50 DH",
    )]
    result = build_invoice([rows], [])
    assert result.details.works_scope == "Travaux électriques"
    assert (result.details.code, result.details.number, result.details.date) == ("BAT12", "13/2025", "07/07/2025")
    assert [item.model_dump(mode="json") for item in result.items] == [
        {"designation": "Travaux électriques", "amount_ht": "1200.50"},
    ]


def test_split_invoice_header_does_not_turn_the_title_into_reference_values():
    rows = [["CLIENT : Entreprise exemple"], ["CODE"], ["N° FACTURE"], ["DATE"], ["FACTURE TRAVAUX 07/07/2025"]]
    result = build_invoice([rows], [])
    assert (result.details.code, result.details.number, result.details.date) == (None, None, None)


def test_invoice_prefers_printed_net_ht_and_keeps_conflicting_net_values_for_review():
    first_page = [["TOTAL HT", "1000,00"], ["TVA 20 %", "200,00"], ["TOTAL TTC", "1200,00"]]
    appendix = [["TOTAL HT", "1250,00"], ["TOTAL NET HT", "1000,00"]]
    result = build_invoice([first_page, appendix], [])
    assert result.fields.amount_ht == Decimal("1000.00")
    assert result.issues == []

    result = build_invoice([first_page, appendix, [["TOTAL NET HT", "1001,00"]]], [])
    assert result.fields.amount_ht is None
    assert any("plusieurs valeurs" in issue for issue in result.issues)


def test_invoice_recovers_the_title_printed_vertically_beside_references(monkeypatch):
    def pages(*_, use_glm, **kwargs):
        if use_glm:
            yield 1, PageRows(cells=[
                ["CLIENT : Entreprise exemple"], ["CODE N° FACTURE DATE"], ["BAT12 01062025 30/06/2025"],
                ["DESIGNATION MONTANT HT"], ["Travaux électriques", "1000"],
                ["TOTAL HT", "1000"], ["TVA 20 %", "200"], ["TOTAL TTC", "1200"],
            ]), "GLM-OCR"
        else:
            yield 1, PageRows(cells=[
                ["FACTURE"], ["BAT12", "01062025"], ["TRAVAUX", "30/06/2025"],
            ]), "Tesseract"

    monkeypatch.setattr("app.services.billing_extraction.document_pages", pages)
    result = extract_invoice(b"fixture", ".pdf")
    assert result.details.document_type == "FACTURE TRAVAUX"
    assert result.details.number == "01062025"


def test_invoice_recovery_completes_partial_page_reads_without_overwriting_values(monkeypatch):
    def pages(*_, use_glm, **kwargs):
        if use_glm:
            yield 1, PageRows(cells=[["CLIENT : Entreprise exemple"], ["TVA 20 %"]]), "GLM-OCR"
            yield 2, PageRows(cells=[["TOTAL HT : 5 000,00 DH"]]), "GLM-OCR"
        else:
            yield 1, PageRows(cells=[["N° facture :", "F003"], ["Date :", "26/06/2025"]]), "Tesseract"
            yield 2, PageRows(cells=[
                ["TOTAL HT", "5001,00"], ["TVA", "1", "000,00"], ["RESTE A REGLER TTC", "6000,00"],
            ]), "Tesseract"

    monkeypatch.setattr("app.services.billing_extraction.document_pages", pages)
    result = extract_invoice(b"fixture", ".pdf")
    assert result.details.client == "Entreprise exemple" and result.details.number == "F003"
    assert result.fields.model_dump(mode="json") == {
        "amount_ht": "5000.00", "vat_rate": "20", "vat_amount": "1000.00", "amount_ttc": "6000.00",
    }
    assert any("Page 2" in issue and "Tesseract" in issue for issue in result.issues)


def test_bordereau_excludes_duplicate_and_invalid_contract_rows():
    content = workbook_bytes([
        ("Unité", "Désignation", "Prix unitaire HT", "Code", "Quantité prévue"),
        ("m²", "Plancher", "125,500 DH", 12, "1 250,050"),
        ("m²", "Porte", 20, "X1", 1),
        ("m²", "Autre porte", 30, "x1", 2),
        ("m²", "Dalle", "illisible", "X2", 3),
        ("m²", "Ligne négative", 10, "X3", "-10"),
        ("m²", "Quantité absente", 10, "X4", None),
        ("m²", "Formule sans valeur calculée", 10, "X5", "=1+1"),
    ], {"D2": "0000"})
    result = upload("/extract-board", content)
    assert result["lines"] == [{
        "code": "0012", "designation": "Plancher", "unit": "m²", "quantity": "1250.050", "unit_price": "125.500",
    }]
    assert len(result["issues"]) == 5


def test_bordereau_reads_excel_columns_without_a_legacy_flag():
    content = workbook_bytes([
        ("Code", "Désignation", "Unité", "Qté marché", "PU DH (HT)"),
        ("A102", "Béton", "m³", 45, "250,00"),
        ("TOTAL HT", None, None, None, 11250),
    ])
    response = client.post("/extract-board", files={"file": ("bordereau.XLSX", content)})
    assert response.status_code == 200
    result = response.json()
    assert result == {
        "lines": [{"code": "A102", "designation": "Béton", "unit": "m³", "quantity": "45", "unit_price": "250.00"}],
        "issues": [],
    }


def test_bordereau_accepts_the_supplied_workbook_headers_without_a_unit_column():
    result = upload("/extract-board", workbook_bytes([
        ("Code", "Désignation", "Quantité", "Prix unitaire (DH)", "Montant total (DH)"),
        ("E1-1", "Terrassement", "7 325,00", 65, 476125),
        (None, "TOTAL GÉNÉRAL", None, None, 476125.0000000004),
    ]))
    assert result == {
        "lines": [{
            "code": "E1-1", "designation": "Terrassement", "unit": None, "quantity": "7325.00", "unit_price": "65",
            "amount_ht": "476125",
        }],
        "issues": [],
        "total_ht": "476125.000000",
    }


def test_bordereau_keeps_complete_reference_lines_when_optional_amounts_are_unreadable():
    result = upload("/extract-board", workbook_bytes([
        ("Code", "Désignation", "Quantité", "Prix unitaire (DH)", "Montant total (DH)"),
        ("E1-1", "Terrassement", 1, 65, "illisible"),
        (None, "TOTAL GÉNÉRAL", None, None, "=SUM(E2:E2)"),
    ]))
    assert result["issues"] == []
    assert result["lines"][0]["unit_price"] == "65"
    assert "amount_ht" not in result["lines"][0] and "total_ht" not in result
    assert any("ligne 2" in warning for warning in result["warnings"])
    assert any("valeur du total général" in warning for warning in result["warnings"])


def test_bordereau_accepts_a_workbook_with_only_the_three_required_columns():
    result = upload("/extract-board", workbook_bytes([
        ("Prix unitaire HT", "Code", "Quantité déclarée"),
        (0, "X1", "0"),
    ]))
    assert result == {
        "lines": [{"code": "X1", "designation": None, "unit": None, "quantity": "0", "unit_price": "0"}],
        "issues": [],
    }


def test_isolated_dashes_in_workbook_and_invoice_numeric_cells_are_zero():
    board = upload("/extract-board", workbook_bytes([
        ("Code", "Quantité", "Prix unitaire HT"),
        ("X1", "—", "- DH"),
        ("X2", None, 10),
    ]))
    assert [(line["code"], line["quantity"], line["unit_price"]) for line in board["lines"]] == [("X1", "0", "0")]
    assert len(board["issues"]) == 1
    invoice = build_invoice([[
        ["Désignation", "Montant HT"], ["Fournitures", "-"],
        ["Total HT", "—"], ["TVA 20 %", "–"], ["Total TTC -"],
    ]], [])
    assert (invoice.fields.amount_ht, invoice.fields.vat_amount, invoice.fields.amount_ttc) == (0, 0, 0)
    assert invoice.items[0].amount_ht == 0


@pytest.mark.parametrize(("filename", "status"), [
    ("bordereau.pdf", 415), ("bordereau.png", 415), ("bordereau.xls", 415), ("bordereau.xlsx", 422),
])
def test_bordereau_rejects_other_formats_and_corrupt_workbooks(filename, status):
    response = client.post("/extract-board", files={"file": (filename, b"classeur invalide")})
    assert response.status_code == status
