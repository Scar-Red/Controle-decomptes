from io import BytesIO

import pytest
from openpyxl import Workbook

from app.billing_extraction import build_invoice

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
    assert upload("/extract-invoice", content) == {
        "fields": {"amount_ht": "1000.00", "vat_rate": "20.0", "vat_amount": "200.00", "amount_ttc": "1200.00"},
        "issues": [],
    }


def test_invoice_pdf_uses_labels_and_leaves_unprinted_ttc_unknown():
    content = pdf(rows=[
        ("Facture fictive",), ("Total HT :", "1 000,00 DH"),
        ("TVA (20 %)", "200,00 DH"),
    ], positions=(35, 200))
    result = upload("/extract-invoice", content, "pdf")
    assert result["fields"] == {
        "amount_ht": "1000.00", "vat_rate": "20", "vat_amount": "200.00", "amount_ttc": None,
    }
    assert len(result["issues"]) == 1


def test_invoice_marks_conflicting_totals_and_rates():
    result = upload("/extract-invoice", workbook_bytes([
        ("Total HT", "1000"), ("Total HT", "2000"),
        ("Taux TVA", "20%"), ("TVA 10%", "10"),
    ]))
    assert result["fields"]["amount_ht"] is None
    assert result["fields"]["vat_rate"] is None
    assert sum("plusieurs valeurs" in issue for issue in result["issues"]) == 2


def test_invoice_reads_summary_under_column_headers():
    result = upload("/extract-invoice", workbook_bytes([
        ("Total HT", "TVA %", "Montant TVA", "Total TTC"),
        (1000, "20%", 200, 1200),
    ]))
    assert result == {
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
        (None, "TOTAL GÉNÉRAL", None, None, "=SUM(E2:E2)"),
    ]))
    assert result == {
        "lines": [{
            "code": "E1-1", "designation": "Terrassement", "unit": None, "quantity": "7325.00", "unit_price": "65",
        }],
        "issues": [],
    }


def test_bordereau_accepts_a_workbook_with_only_the_three_required_columns():
    result = upload("/extract-board", workbook_bytes([
        ("Prix unitaire HT", "Code", "Quantité déclarée"),
        (0, "X1", "0"),
    ]))
    assert result == {
        "lines": [{"code": "X1", "designation": None, "unit": None, "quantity": "0", "unit_price": "0"}],
        "issues": [],
    }


@pytest.mark.parametrize(("filename", "status"), [
    ("bordereau.pdf", 415), ("bordereau.png", 415), ("bordereau.xls", 415), ("bordereau.xlsx", 422),
])
def test_bordereau_rejects_other_formats_and_corrupt_workbooks(filename, status):
    response = client.post("/extract-board", files={"file": (filename, b"classeur invalide")})
    assert response.status_code == status
