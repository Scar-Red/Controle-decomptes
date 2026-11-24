from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.main import app


client = TestClient(app)

LINE = {
    "code": "A102", "designation": "Travaux", "unit": "m²", "quantity": "45",
    "previous_quantity": "70", "month_quantity": "40", "cumulative_quantity": "110",
    "unit_price": "250", "amount": "27500",
}
CONTRACT = [{"code": "A102", "unit": "m²", "unit_price": "250"}]
HISTORY = [
    {"code": "A102", "quantity": "20", "source": "D-01 v1"},
    {"code": "A102", "quantity": "50", "source": "D-02 v1"},
    {"code": "B208", "quantity": "80", "source": "D-02 v1"},
]
HEADINGS = (
    "Code", "Désignation", "Unité", "Quantité", "Quantité précédente",
    "Quantité du mois", "Quantité cumulée", "Prix unitaire HT", "Montant HT",
)


def checked(lines, *, contract=CONTRACT, history=HISTORY):
    response = client.post("/check", json={"lines": lines, "contract": contract, "history": history})
    assert response.status_code == 200
    return response.json()


def test_health_and_contract():
    assert client.get("/health").json() == {"status": "ok"}
    schema = client.get("/openapi.json").json()
    assert {"get"} <= schema["paths"]["/health"].keys()
    assert "multipart/form-data" in schema["paths"]["/extract"]["post"]["requestBody"]["content"]
    assert "application/json" in schema["paths"]["/check"]["post"]["requestBody"]["content"]


def test_consistent_statement_and_exact_decimals():
    assert checked([LINE]) == {"status": "CONFORME", "anomalies": []}
    line = {
        **LINE, "quantity": "0.1", "previous_quantity": "0.1", "month_quantity": "0.2",
        "cumulative_quantity": "0.3", "unit_price": "0.7", "amount": "0.21",
    }
    assert checked([line], contract=[{"code": "A102", "unit_price": "0.7"}], history=[
        {"code": "A102", "quantity": "0.1", "source": "D-01 v1"},
    ])["status"] == "CONFORME"


def test_missing_code_is_not_price_blockage():
    result = checked([{**LINE, "code": "X999", "previous_quantity": "0", "month_quantity": "110"}])
    assert result["status"] == "ERREUR"
    assert [(item["rule"], item["code"]) for item in result["anomalies"]] == [("RM-01", "X999")]


def test_duplicate_marks_every_occurrence():
    result = checked([LINE, {**LINE, "code": "a102 "}])
    assert result["status"] == "BLOCAGE"
    assert [(item["rule"], item["evidence"]["line"]) for item in result["anomalies"]] == [
        ("RM-02", 1), ("RM-02", 2),
    ]


def test_price_is_blocking_and_uses_declared_price_for_amount():
    result = checked([{**LINE, "unit_price": "275", "amount": "30250"}])
    assert result["status"] == "BLOCAGE"
    anomaly, = result["anomalies"]
    assert (anomaly["rule"], anomaly["observed"], anomaly["expected"]) == ("RM-03", "275", "250")


def test_previous_quantity_uses_only_historical_quantity_for_the_same_code():
    result = checked([{**LINE, "previous_quantity": "65", "cumulative_quantity": "105", "amount": "26250"}])
    assert result["status"] == "ALERTE"
    anomaly, = result["anomalies"]
    assert (anomaly["rule"], anomaly["observed"], anomaly["expected"]) == ("RM-04", "65", "70")
    assert anomaly["evidence"] == {"line": 1, "difference": "-5", "history": [
        {"quantity": "20", "source": "D-01 v1"}, {"quantity": "50", "source": "D-02 v1"},
    ]}


def test_calculation_controls_use_the_displayed_values():
    result = checked([{**LINE, "cumulative_quantity": "111", "amount": "27500"}])
    assert result["status"] == "ECART"
    assert [(item["rule"], item["expected"]) for item in result["anomalies"]] == [
        ("RM-05", "110"), ("RM-06", "27750"),
    ]


def test_calculation_error_takes_priority_over_history_alert():
    result = checked([{**LINE, "previous_quantity": "65", "cumulative_quantity": "106", "amount": "26500"}])
    assert result["status"] == "ECART"
    assert {item["rule"] for item in result["anomalies"]} == {"RM-04", "RM-05"}


def test_critical_unknown_is_review_without_invented_price():
    result = checked([{**LINE, "unit_price": None}])
    assert result["status"] == "REVUE"
    anomaly, = result["anomalies"]
    assert anomaly["rule"] == "RM-07"
    assert anomaly["evidence"]["fields"] == ["unit_price"]


def spreadsheet(*rows, headings=HEADINGS):
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Détail"
    worksheet.append(("Décompte fictif",))
    worksheet.append(headings)
    for row in rows:
        worksheet.append(row)
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def test_xlsx_reorders_quantities_by_header_and_normalizes_amount():
    headings = (*HEADINGS[:3], HEADINGS[5], HEADINGS[4], HEADINGS[3], *HEADINGS[6:])
    response = client.post("/extract", files={"file": (
        "decompte.xlsx", spreadsheet(
            ("A102", "Travaux", "m²", 40, 70, "45", 110, "250", "27\u202f500,00"),
            ("TOTAL HT", "", "", "", "", "", "", "", "27\u202f500,00"),
            headings=headings,
        ),
    )})
    assert response.status_code == 200
    assert response.json() == {"lines": [{**LINE, "amount": "27500.00"}], "issues": []}


def test_xlsx_formula_without_cached_value_requests_review():
    response = client.post("/extract", files={"file": (
        "decompte.xlsx", spreadsheet(("A102", "Travaux", "m²", 45, 70, 40, 110, 250, "=G3*H3")),
    )})
    result = response.json()
    assert result["lines"][0]["amount"] is None
    assert result["issues"][0]["evidence"] == {"worksheet": "Détail", "row": 3, "line": 1, "fields": ["amount"]}


def pdf(native: bool = True):
    positions = (35, 95, 210, 260, 345, 460, 560, 665, 770)
    contents = []
    if native:
        for y, values in [(550, HEADINGS), (520, LINE.values())]:
            for x, value in zip(positions, values):
                contents.append(f"BT /F1 9 Tf {x} {y} Td ({value}) Tj ET".encode("cp1252"))
    stream = b"\n".join(contents)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 880 600] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
    ]
    result = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, value in enumerate(objects, start=1):
        offsets.append(len(result))
        result.extend(f"{index} 0 obj\n".encode() + value + b"\nendobj\n")
    xref = len(result)
    result.extend(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        result.extend(f"{offset:010} 00000 n \n".encode())
    result.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(result)


def test_pdf_extracts_native_text_by_columns():
    response = client.post("/extract", files={"file": ("decompte.pdf", pdf())})
    assert response.status_code == 200
    assert response.json() == {"lines": [LINE], "issues": []}


def test_pdf_without_readable_table_requests_review(monkeypatch):
    monkeypatch.setattr("app.pdf_extraction.shutil.which", lambda _: None)
    response = client.post("/extract", files={"file": ("decompte.pdf", pdf(native=False))})
    assert response.status_code == 200
    assert response.json()["lines"] == []
    assert response.json()["issues"][0]["severity"] == "REVUE"


@pytest.mark.parametrize(("filename", "status"), [
    ("decompte.pdf", 422), ("decompte.xlsx", 422), ("decompte.xls", 415),
])
def test_unreadable_or_unsupported_file(filename, status):
    assert client.post("/extract", files={"file": (filename, b"not a document")}).status_code == status
