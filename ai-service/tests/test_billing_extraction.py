from io import BytesIO

from openpyxl import Workbook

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


def test_bordereau_excludes_duplicate_and_invalid_contract_rows():
    content = pdf(rows=[
        ("Unité", "Désignation", "Prix unitaire HT", "Code"),
        ("m²", "Plancher", "125,500 DH", "0012"),
        ("m²", "Porte", 20, "X1"),
        ("m²", "Autre porte", 30, "x1"),
        ("m²", "Dalle", "illisible", "X2"),
        ("m²", "Ligne négative", "-10", "X3"),
    ], positions=(35, 110, 300, 450))
    result = upload("/extract-board", content, "pdf")
    assert result["lines"] == [{"code": "0012", "designation": "Plancher", "unit": "m²", "unit_price": "125.500"}]
    assert len(result["issues"]) == 3


def test_bordereau_reads_native_pdf_columns():
    result = upload("/extract-board", pdf(rows=[
        ("Code", "Désignation", "Unité", "Prix unitaire HT"),
        ("A102", "Béton", "m³", "250,00"),
    ], positions=(35, 95, 210, 285)), "pdf")
    assert result == {
        "lines": [{"code": "A102", "designation": "Béton", "unit": "m³", "unit_price": "250.00"}], "issues": [],
    }


def test_bordereau_rejects_excel_even_with_historical_flag():
    response = client.post(
        "/extract-board", params={"legacy_xlsx": "true"},
        files={"file": ("bordereau.xlsx", b"classeur")},
    )
    assert response.status_code == 415
