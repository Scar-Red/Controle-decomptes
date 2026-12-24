from decimal import Decimal
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.controllers.invoices import STATEMENT_CONTROL_PATH
from app.invoice_api import app as invoice_app
from app.services.statement_extraction import extract_totals
from app.main import app


client = TestClient(app)
invoice_client = TestClient(invoice_app)

LINE = {
    "code": "A102", "designation": "Travaux", "unit": "m²", "quantity": "45",
    "previous_quantity": "70", "month_quantity": "40", "cumulative_quantity": "110",
    "unit_price": "250", "amount": "27500",
}
CONTRACT = [{"code": "A102", "unit": "m²", "quantity": "45", "unit_price": "250"}]
PREVIOUS = {"source": "D-02 v1", "lines": [
    {"code": "a102", "cumulative_quantity": "70"},
    {"code": "B208", "cumulative_quantity": "80"},
]}
HEADINGS = (
    "Code", "Désignation", "Unité", "Quantité", "Quantité précédente",
    "Quantité du mois", "Quantité cumulée", "Prix unitaire HT", "Montant HT",
)


def checked(lines, *, contract=CONTRACT, previous=PREVIOUS, totals=None):
    response = client.post("/check", json={
        "lines": lines, "contract": contract, "previous_statement": previous, "totals": totals,
    })
    assert response.status_code == 200
    return response.json()


def test_health_and_contract():
    assert client.get("/health").json() == {"status": "ok"}
    schema = client.get("/openapi.json").json()
    assert {"get"} <= schema["paths"]["/health"].keys()
    assert "application/json" in schema["paths"]["/check"]["post"]["requestBody"]["content"]
    assert set(schema["components"]["schemas"]["BoardLine"]["required"]) == {"code", "quantity", "unit_price"}
    assert "quantity" in schema["components"]["schemas"]["ContractLine"]["properties"]


@pytest.mark.parametrize(("api", "route"), [
    (client, "/extract-board"), (client, "/extract-document"), (invoice_client, "/extract-invoice"),
])
def test_upload_contract_exposes_binary_file_and_explains_missing_attachment(api, route):
    schema = api.get("/openapi.json").json()
    content = schema["paths"][route]["post"]["requestBody"]["content"]
    name = content["multipart/form-data"]["schema"]["$ref"].rsplit("/", 1)[-1]
    form = schema["components"]["schemas"][name]
    assert form["required"] == ["file"]
    assert form["properties"]["file"]["format"] == "binary"

    for payload in ({"json": {}}, {"files": {"file": (None, "document.pdf")}}):
        response = api.post(route, **payload)
        assert response.status_code == 422
        error, = response.json()["detail"]
        assert error["loc"] == ["body", "file"]
        assert "multipart/form-data" in error["msg"]


def test_ocr_validation_lists_allowed_profiles():
    response = client.post(
        "/extract-document",
        params={"profile": "décompte"},
        files={"file": ("decompte.pdf", pdf(), "application/pdf")},
    )
    assert response.status_code == 422
    error, = response.json()["detail"]
    assert error["loc"] == ["query", "profile"]
    assert all(profile in error["msg"] for profile in ("texte", "decompte", "facture"))


def test_swagger_check_example_returns_conforme():
    schema = client.get("/openapi.json").json()
    content = schema["paths"]["/check"]["post"]["requestBody"]["content"]
    example = content["application/json"]["examples"]["decompte-conforme"]["value"]
    response = client.post("/check", json=example)
    assert response.status_code == 200
    assert response.json() == {"status": "CONFORME", "anomalies": []}


def test_check_validation_identifies_required_fields_and_invalid_decimal():
    missing = client.post("/check", json={})
    assert missing.status_code == 422
    assert [issue["loc"] for issue in missing.json()["detail"]] == [["body", "lines"], ["body", "contract"]]

    invalid = client.post("/check", json={"lines": [{**LINE, "unit_price": "250,00"}], "contract": CONTRACT})
    assert invalid.status_code == 422
    error, = invalid.json()["detail"]
    assert error["loc"] == ["body", "lines", 0, "unit_price"]
    assert "séparateur décimal" in error["msg"]


def test_consistent_statement_and_exact_decimals():
    assert checked([LINE]) == {"status": "CONFORME", "anomalies": []}
    line = {
        **LINE, "quantity": "0.1", "previous_quantity": "0.1", "month_quantity": "0.2",
        "cumulative_quantity": "0.3", "unit_price": "0.7", "amount": "0.21",
    }
    previous = {"source": "D-01 v1", "lines": [{"code": "A102", "cumulative_quantity": "0.1"}]}
    contract = [{"code": "A102", "quantity": "0.100000", "unit_price": "0.7"}]
    assert checked([line], contract=contract, previous=previous)["status"] == "CONFORME"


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


def test_contract_quantity_is_compared_separately_from_monthly_and_cumulative_quantities():
    result = checked([{**LINE, "quantity": "46", "unit_price": "275", "amount": "30250"}])
    assert result["status"] == "BLOCAGE"
    assert [(item["rule"], item["observed"], item["expected"]) for item in result["anomalies"]] == [
        ("RM-03", "275", "250"), ("RM-09", "46", "45"),
    ]


def test_historical_board_with_no_quantity_reports_a_reference_alert():
    result = checked([LINE], contract=[{"code": "A102", "unit_price": "250"}])
    assert result["status"] == "ALERTE"
    anomaly, = result["anomalies"]
    assert (anomaly["rule"], anomaly["expected"], anomaly["evidence"]) == ("RM-09", None, {"line": 1})


def test_previous_quantity_uses_the_predecessors_cumulative_quantity_for_the_same_code():
    result = checked([{**LINE, "previous_quantity": "65", "cumulative_quantity": "105", "amount": "26250"}])
    assert result["status"] == "ALERTE"
    anomaly, = result["anomalies"]
    assert (anomaly["rule"], anomaly["observed"], anomaly["expected"]) == ("RM-04", "65", "70")
    assert anomaly["evidence"] == {
        "line": 1, "difference": "-5",
        "previous_statement": {"source": "D-02 v1", "cumulative_quantity": "70", "code_present": True},
    }


def test_cumulative_quantities_roll_forward_over_three_statements():
    quantities = [
        ("0.00", "2535.00", "2535.00"),
        ("2535.00", "1677.43", "4212.43"),
        ("4212.43", "3059.63", "7272.06"),
    ]
    contract = [{"code": "E1-1", "unit": "m³", "quantity": "7325.00", "unit_price": "65.00"}]
    previous = None
    for number, (opening, month, cumulative) in enumerate(quantities, start=1):
        line = {
            "code": "E1-1", "unit": "m³", "quantity": "7325.00",
            "previous_quantity": opening, "month_quantity": month, "cumulative_quantity": cumulative,
            "unit_price": "65.00", "amount": str(Decimal(cumulative) * Decimal("65.00")),
        }
        assert checked([line], contract=contract, previous=previous) == {"status": "CONFORME", "anomalies": []}
        previous = {"source": f"D-{number:02} v1", "lines": [{"code": "E1-1", "cumulative_quantity": cumulative}]}


@pytest.mark.parametrize(("prior_lines", "expected"), [
    ([], None),
    ([{"code": "A102", "cumulative_quantity": None}], None),
    ([{"code": "A102", "cumulative_quantity": "70"}, {"code": "a102", "cumulative_quantity": "80"}], None),
])
def test_report_distinguishes_an_absent_code_from_an_unusable_cumulative(prior_lines, expected):
    result = checked([LINE], previous={"source": "D-02 v1", "lines": prior_lines})
    anomaly, = result["anomalies"]
    assert (anomaly["rule"], anomaly["expected"], anomaly["severity"]) == ("RM-04", expected, "ALERTE")
    assert anomaly["evidence"]["previous_statement"]["code_present"] is bool(prior_lines)
    assert anomaly["evidence"]["difference"] is None


def test_previous_uses_code_not_row_order_and_tolerates_ocr_dashes():
    previous = {"source": "DP1", "lines": [
        {"code": "E11", "cumulative_quantity": "10"},
        {"code": "e1 – 1", "cumulative_quantity": "70"},
    ]}
    result = checked([dict(LINE, code="E1‑1")], contract=[dict(CONTRACT[0], code="E1-1")], previous=previous)
    assert result == {"status": "CONFORME", "anomalies": []}


def test_new_item_and_real_zero_are_distinct_from_missing_previous_code():
    prior = {"source": "DP1", "lines": [{"code": "B208", "cumulative_quantity": "70"}]}
    problem, = checked([LINE], previous=prior)["anomalies"]
    assert problem["expected"] is None and not problem["evidence"]["previous_statement"]["code_present"]
    new = dict(LINE, previous_quantity="0", cumulative_quantity="40", amount="10000")
    assert checked([new], previous=prior)["anomalies"] == []
    prior["lines"].append({"code": "A102", "cumulative_quantity": "0.00"})
    problem, = checked([LINE], previous=prior)["anomalies"]
    assert problem["expected"] == "0.00" and problem["evidence"]["previous_statement"]["code_present"]
    assert checked([LINE], previous=None)["anomalies"][0]["expected"] == "0"


def test_repeated_code_uses_unique_price_without_hiding_duplicate_or_quantity_discrepancy():
    previous = {"source": "DP1", "lines": [
        {"code": "B15-39", "unit_price": "10296.00", "cumulative_quantity": "9"},
        {"code": "B15-39", "unit_price": "9450.00", "cumulative_quantity": "2"},
    ]}
    rows = [dict(LINE, code="B15-39", unit_price=price, previous_quantity=quantity)
            for price, quantity in [("9450", "2.00"), ("10296", "9.00")]]
    findings = checked(rows, previous=previous)["anomalies"]
    assert sum(a["rule"] == "RM-02" for a in findings) == 2
    assert not any(a["rule"] == "RM-04" for a in findings)
    rows[0]["previous_quantity"] = "9"
    alert, = [a for a in checked(rows, previous=previous)["anomalies"] if a["rule"] == "RM-04"]
    assert alert["expected"] == "2" and alert["evidence"]["line"] == 1
    assert alert["evidence"]["previous_statement"]["unit_price"] == "9450"
    previous["lines"][0]["unit_price"] = "9450"
    assert [a["expected"] for a in checked(rows, previous=previous)["anomalies"]
            if a["rule"] == "RM-04"] == [None, None]


def test_calculation_controls_use_the_displayed_values():
    result = checked([{**LINE, "cumulative_quantity": "111", "amount": "27500"}])
    assert result["status"] == "ECART"
    assert [(item["rule"], item["expected"]) for item in result["anomalies"]] == [
        ("RM-05", "110"), ("RM-06", "27750"),
    ]


@pytest.mark.parametrize(("difference", "status"), [
    ("100", "CONFORME"), ("-100", "CONFORME"), ("100.01", "ECART"), ("-100.01", "ECART"),
])
def test_ht_tolerance_is_inclusive_for_lines_and_totals(difference, status):
    observed = Decimal("27500") + Decimal(difference)
    line = {**LINE, "amount": str(observed)}
    result = checked([line], totals=[{"amount_ht": str(observed + Decimal(difference))}])
    assert result["status"] == status
    expected_rules = {"RM-06", "RM-08"} if status == "ECART" else set()
    assert {item["rule"] for item in result["anomalies"]} == expected_rules


def test_equal_previous_and_monthly_quantities_skip_cumulative_addition_only():
    line = {**LINE, "previous_quantity": "40.0", "month_quantity": "40", "cumulative_quantity": "110", "amount": "27000"}
    result = checked([line])
    assert {item["rule"] for item in result["anomalies"]} == {"RM-04", "RM-06"}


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


def test_total_ht_checks_use_the_declared_amounts_for_each_scope():
    lines = [{**LINE, "page": 1}, {**LINE, "code": "B208", "page": 2, "previous_quantity": "80",
                                    "cumulative_quantity": "120", "amount": "30000"}]
    contract = [*CONTRACT, {"code": "B208", "quantity": "45", "unit_price": "250"}]
    pages = [{"page": 1, "amount_ht": "27500"}, {"page": 2, "amount_ht": "30000"}]
    assert checked(lines, contract=contract, totals=pages)["status"] == "CONFORME"
    result = checked(lines, contract=contract, totals=[
        {**pages[0], "amount_ht": "27000"}, pages[1], {"amount_ht": "58000"},
    ])
    assert result["status"] == "ECART"
    assert [(item["rule"], item["evidence"], item["expected"]) for item in result["anomalies"]] == [
        ("RM-08", {"page": 1, "difference": "-500", "tolerance": "100"}, "27500"),
        ("RM-08", {"difference": "500", "tolerance": "100"}, "57500"),
    ]
    partial = checked(lines, contract=contract, totals=[pages[0]])
    assert [(item["rule"], item["severity"]) for item in partial["anomalies"]] == [("RM-08", "REVUE")]


def test_generic_footers_on_distinct_pages_are_checked_against_their_pages():
    totals = extract_totals([
        ("total", 1, Decimal("27500")),
        ("total", 2, Decimal("30000")),
        ("grand", 2, Decimal("57500")),
    ])
    assert [total.model_dump(mode="json") for total in totals] == [
        {"page": None, "amount_ht": "57500"},
        {"page": 1, "amount_ht": "27500"},
        {"page": 2, "amount_ht": "30000"},
    ]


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
    response = client.post(STATEMENT_CONTROL_PATH, params={"legacy_xlsx": "true"}, files={"file": (
        "decompte.xlsx", spreadsheet(
            ("A102", "Travaux", "m²", 40, 70, "45", 110, "250", "27\u202f500,00"),
            ("TOTAL HT", "", "", "", "", "", "", "", "27\u202f500,00"),
            headings=headings,
        ),
    )})
    assert response.status_code == 200
    result = response.json()
    assert result.pop("records") == [{
        "code": "A102", "previous_quantity": "70.00", "month_quantity": "40.00",
        "cumulative_quantity": "110.00", "unit_price": "250.00", "amount": "27500.00",
    }]
    assert result == {
        "lines": [{**LINE, "amount": "27500.00"}], "issues": [],
        "totals": [{"page": None, "amount_ht": "27500.00"}],
    }


def test_xlsx_formula_without_cached_value_requests_review():
    response = client.post(STATEMENT_CONTROL_PATH, params={"legacy_xlsx": "true"}, files={"file": (
        "decompte.xlsx", spreadsheet(("A102", "Travaux", "m²", 45, 70, 40, 110, 250, "=G3*H3")),
    )})
    result = response.json()
    assert result["lines"][0]["amount"] is None
    assert result["records"][0]["amount"] == ""
    assert result["issues"][0]["evidence"] == {"worksheet": "Détail", "row": 3, "line": 1, "fields": ["amount"]}


def pdf(native: bool = True, rows=None, positions=(35, 95, 210, 260, 345, 460, 560, 665, 770)):
    contents = []
    if native:
        rows = [HEADINGS, LINE.values()] if rows is None else rows
        for index, values in enumerate(rows):
            y = 550 - index * 30
            for x, value in zip(positions, values):
                text = str(value).replace("\\", "\\\\").replace("(", r"\(").replace(")", r"\)")
                contents.append(f"BT /F1 9 Tf {x} {y} Td ({text}) Tj ET".encode("cp1252"))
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


@pytest.mark.parametrize(("api", "route"), [
    (invoice_client, "/extract-invoice?type_document=decompte"),
    (client, "/extract-document?profile=decompte&allow_fallback=true"),
])
def test_pdf_exports_normalized_statement_lines(api, route):
    row = ("A102", "Travaux", "m²", "45", "-", "11,105", "11,105", "250,555", "2 782,42")
    incomplete = ("B208", "Finitions", "m²", "10", "2", "", "2", "100", "")
    response = api.post(route, files={"file": ("decompte.pdf", pdf(rows=[HEADINGS, row, incomplete]))})
    assert response.status_code == 200
    assert response.json() == [
        {
            "code": "A102", "previous_quantity": "0.00", "month_quantity": "11.11",
            "cumulative_quantity": "11.11", "unit_price": "250.56", "amount": "2782.42",
        },
        {
            "code": "B208", "previous_quantity": "2.00", "month_quantity": "",
            "cumulative_quantity": "2.00", "unit_price": "100.00", "amount": "",
        },
    ]


def test_pdf_reads_cumulative_quantity_and_price_in_reordered_statement_columns():
    headings = (
        "Code", "Désignation", "U", "Qté marché", "PU DH (HT)",
        "Quantité précédente", "Quantité du mois", "Quantité cumulée", "Montant DH HT",
    )
    row = ("E1-1", "Terrassements", "m³", "7 325.00", "65.00", "2535.00", "1677.43", "4212.43", "273807.96")
    response = invoice_client.post(
        "/extract-invoice?type_document=decompte", files={"file": ("decompte.pdf", pdf(rows=[headings, row]))},
    )
    assert response.status_code == 200
    assert response.json() == [{
        "code": "E1-1",
        "previous_quantity": "2535.00", "month_quantity": "1677.43", "cumulative_quantity": "4212.43",
        "unit_price": "65.00", "amount": "273807.96",
    }]


def test_pdf_reads_footer_totals_outside_the_service_lines():
    rows = [
        HEADINGS, LINE.values(),
        ("", "TOTAL PAGE : 27 500,00 DH", "", "", "", "", "", "", ""),
        ("", "", "", "", "", "", "TOTAL GÉNÉRAL HT", "", "27 500,00 DH"),
        ("", "TOTAL TTC", "", "", "", "", "", "", "33 000,00"),
    ]
    response = client.post(STATEMENT_CONTROL_PATH, files={"file": ("decompte.pdf", pdf(rows=rows))})
    assert response.status_code == 200
    result = response.json()
    assert len(result.pop("records")) == 1
    assert result == {
        "lines": [{**LINE, "page": 1}], "issues": [],
        "totals": [{"page": None, "amount_ht": "27500.00"}, {"page": 1, "amount_ht": "27500.00"}],
    }


def test_pdf_without_readable_table_requests_review(monkeypatch, tmp_path):
    monkeypatch.setenv("GLM_OCR_MODEL_DIR", str(tmp_path / "sans-modele"))
    monkeypatch.setattr("app.services.pdf_extraction.shutil.which", lambda _: None)
    response = client.post(STATEMENT_CONTROL_PATH, files={"file": ("decompte.pdf", pdf(native=False))})
    assert response.status_code == 200
    assert response.json()["lines"] == []
    assert response.json()["records"] == []
    assert response.json()["issues"][0]["severity"] == "REVUE"


@pytest.mark.parametrize(("filename", "status"), [
    ("decompte.pdf", 422), ("decompte.png", 415), ("decompte.jpeg", 415),
    ("decompte.xlsx", 415), ("decompte.xls", 415),
])
def test_unreadable_or_unsupported_file(filename, status):
    response = invoice_client.post("/extract-invoice?type_document=decompte", files={"file": (filename, b"not a document")})
    assert response.status_code == status
